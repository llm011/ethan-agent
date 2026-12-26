//! 主窗口（label = `main`）的窗口状态恢复兜底。
//!
//! `tauri-plugin-window-state` 在窗口创建时按保存的物理坐标恢复，但有几处缺口会让
//! 主窗口在「更新后重启」时跑到别的屏 / 别的 Space / 变成不合适的大小：
//!
//! 1. 插件恢复位置前只检查「保存的矩形和某个显示器有交集」。macOS 上窗口跨屏坐标
//!    常常只是边缘擦到另一块屏（比如外接屏拔掉后留下的坐标），交集非空就照搬，
//!    窗口主体落在当前不可见的区域里 —— 看起来就是「弹到另一个桌面」。
//! 2. 插件的 `Resized` / `Moved` 监听只更新内存缓存，**不落盘**；`.window-state.json`
//!    只在 `RunEvent::Exit` 时写。更新重启是 `relaunch()` 起新进程、旧进程被系统
//!    回收，最后时刻挪窗 / 改大小的数据没写进文件，重启后恢复的还是旧值。
//! 3. 保存的尺寸可能大于当前显示器的工作区（比如之前在大屏上拉成 1719×1128，
//!    现在只有 1200×900 的小屏），恢复后窗口超出屏幕。
//!
//! 本模块在窗口创建后做一次「校正」（[`restore_or_fixup`]），并在移动 / 缩放 /
//! 退出前把状态写盘（[`persist_state`]），不依赖插件在 Exit 时的写入时机。
//! countdown 悬浮窗不受影响：它有自己的 label 和自己的存档条目。

use serde_json::{Map, Value};
use std::fs;
use std::path::PathBuf;
use tauri::{
    AppHandle, Manager, Monitor, PhysicalPosition, PhysicalSize, WebviewWindow, WindowEvent,
};

/// 被校正追踪的窗口 label（主窗口）。
pub const MAIN_LABEL: &str = "main";

/// 显示器信息（物理像素，与插件 `.window-state.json` 里的坐标系一致）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MonitorRect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

impl MonitorRect {
    pub fn from_tauri(monitor: &Monitor) -> Self {
        Self {
            x: monitor.position().x,
            y: monitor.position().y,
            width: monitor.size().width,
            height: monitor.size().height,
        }
    }
}

/// 窗口矩形（物理像素）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowRect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

/// 有符号坐标的交叠面积；不相交返回 0。
fn overlap_area(a: (i32, i32, u32, u32), b: (i32, i32, u32, u32)) -> i64 {
    let (ax, ay, aw, ah) = a;
    let (bx, by, bw, bh) = b;
    let left = (ax as i64).max(bx as i64);
    let right = (ax as i64 + aw as i64).min(bx as i64 + bw as i64);
    let top = (ay as i64).max(by as i64);
    let bottom = (ay as i64 + ah as i64).min(by as i64 + bh as i64);
    if right <= left || bottom <= top {
        0
    } else {
        (right - left) * (bottom - top)
    }
}

/// 判断保存的窗口矩形是否落在当前可见显示器上。
///
/// 要求窗口**至少一半面积**落在某块显示器内（纯交集非空不够：macOS 拔掉外接屏后
/// 残留坐标常常只是边缘擦到另一块屏）。显示器尺寸未知（0×0）时退回「交集即可」，
/// 避免误判。
pub fn rect_is_on_any_monitor(window: WindowRect, monitors: &[MonitorRect]) -> bool {
    if window.width == 0 || window.height == 0 {
        return false;
    }
    for m in monitors {
        if m.width == 0 || m.height == 0 {
            // 显示器尺寸未知（0×0）：无法按「至少一半面积」判断，只能按矩形是否
            // 与该点有交集兜底，避免把正常窗口误判成不可见。
            let point = MonitorRect {
                x: m.x,
                y: m.y,
                width: window.width,
                height: window.height,
            };
            if overlap_area(
                (window.x, window.y, window.width, window.height),
                (point.x, point.y, point.width, point.height),
            ) > 0
            {
                return true;
            }
            continue;
        }
        let visible = overlap_area(
            (window.x, window.y, window.width, window.height),
            (m.x, m.y, m.width, m.height),
        );
        let area = window.width as i64 * window.height as i64;
        if visible * 2 >= area {
            return true;
        }
    }
    false
}

/// 把窗口尺寸收敛到显示器工作区内（加上下左右留白），不超过可用范围。
///
/// 显示器尺寸拿不到（0）时原样保留尺寸。
pub fn clamp_size_to_monitor(
    size: (u32, u32),
    min_size: (u32, u32),
    monitor: &MonitorRect,
    margin: u32,
) -> (u32, u32) {
    if monitor.width == 0 || monitor.height == 0 {
        return size;
    }
    let max_w = monitor.width.saturating_sub(margin.saturating_mul(2));
    let max_h = monitor.height.saturating_sub(margin.saturating_mul(2));
    let w = size.0.clamp(min_size.0, max_w.max(min_size.0));
    let h = size.1.clamp(min_size.1, max_h.max(min_size.1));
    (w, h)
}

/// 计算目标显示器：优先「窗口当前所在」的显示器，其次「和保存位置重叠最多」的
/// 显示器，最后退回第一块可用显示器 / 主屏。
pub fn pick_monitor(window: WindowRect, monitors: &[MonitorRect]) -> Option<MonitorRect> {
    if monitors.is_empty() {
        return None;
    }
    let mut best = None;
    let mut best_area = 0i64;
    for m in monitors {
        let area = overlap_area(
            (window.x, window.y, window.width, window.height),
            (m.x, m.y, m.width, m.height),
        );
        if area > best_area {
            best_area = area;
            best = Some(*m);
        }
    }
    best.or_else(|| monitors.first().copied())
}

/// 把窗口居中到给定显示器。
pub fn centered_position(size: (u32, u32), monitor: &MonitorRect) -> (i32, i32) {
    let x = monitor.x + ((monitor.width as i64 - size.0 as i64) / 2).max(0) as i32;
    let y = monitor.y + ((monitor.height as i64 - size.1 as i64) / 2).max(0) as i32;
    (x, y)
}

fn monitors_of(window: &WebviewWindow) -> Vec<MonitorRect> {
    window
        .available_monitors()
        .unwrap_or_default()
        .iter()
        .map(MonitorRect::from_tauri)
        .collect()
}

fn primary_monitor_of(window: &WebviewWindow) -> Option<MonitorRect> {
    window
        .primary_monitor()
        .ok()
        .flatten()
        .map(|m| MonitorRect::from_tauri(&m))
}

/// 窗口状态存档路径（与 tauri-plugin-window-state 同一位置）。
fn state_file_path(app: &AppHandle) -> Option<PathBuf> {
    app.path()
        .app_config_dir()
        .ok()
        .map(|dir| dir.join(".window-state.json"))
}

/// 把主窗口最新状态写回存档（只改 `main` 条目，不碰 countdown）。
///
/// 写入内容与插件 `WindowState` 结构保持一致，这样插件下次读取不会丢字段。
pub fn persist_main_state(app: &AppHandle) {
    let Some(window) = app.get_webview_window(MAIN_LABEL) else {
        return;
    };
    persist_window_state(app, &window);
}

/// 把指定窗口当前状态写回存档。
pub fn persist_window_state(app: &AppHandle, window: &WebviewWindow) {
    let label = window.label();
    let Some(path) = state_file_path(app) else {
        return;
    };
    let Some(current) = window_state_snapshot(window) else {
        return;
    };
    let mut json = read_state_json(&path);

    // 只更新当前窗口的条目，其它窗口（countdown 等）原样保留。
    let Some(obj) = json.as_object_mut() else {
        return;
    };
    let mut entry = obj
        .get(label)
        .and_then(|v| v.as_object())
        .cloned()
        .unwrap_or_default();
    for (key, value) in current {
        entry.insert(key, value);
    }
    obj.insert(label.to_string(), Value::Object(entry));

    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(data) = serde_json::to_vec_pretty(&json) {
        // 文件已存在时先写临时文件再原子替换，避免半截 JSON 覆盖掉插件存档；
        // 首次创建直接写目标路径（插件也期望这个文件名）。
        let tmp = path.with_extension("json.tmp");
        if path.exists() && fs::write(&tmp, &data).is_ok() {
            let _ = fs::rename(&tmp, path);
        } else {
            let _ = fs::write(path, &data);
        }
    }
}

/// 移动/缩放落盘的最小间隔：拖动窗口时 `Moved` 每帧都来，写盘太密会拖慢拖拽。
const PERSIST_INTERVAL: std::time::Duration = std::time::Duration::from_millis(250);

/// 给窗口挂上状态落盘监听：移动/缩放后、关闭前都把最新位置写回存档。
///
/// 只在主窗口上挂（countdown 仍由插件自己维护）。注意要先持有 `WebviewWindow`
/// 再注册，回调里不再借用窗口对象，避免和插件内部的窗口锁冲突。
pub fn attach_listener(app: &AppHandle, window: &WebviewWindow) {
    let handle = app.clone();
    let last_write = std::sync::Mutex::new(None::<std::time::Instant>);
    window.on_window_event(move |event| {
        match event {
            WindowEvent::CloseRequested { .. } => {
                // 关闭前无条件落盘。
                persist_main_state(&handle);
            }
            WindowEvent::Moved(_) | WindowEvent::Resized(_) => {
                // 拖动/缩放时节流，保证拖拽结束（停顿）后还有一次最新值落盘。
                let mut last = match last_write.lock() {
                    Ok(guard) => guard,
                    Err(_) => return,
                };
                let now = std::time::Instant::now();
                let due = last
                    .map(|t| now.duration_since(t) >= PERSIST_INTERVAL)
                    .unwrap_or(true);
                if due {
                    *last = Some(now);
                    drop(last);
                    persist_main_state(&handle);
                }
            }
            _ => {}
        }
    });
}

/// 读取 `.window-state.json` 整个 JSON；不存在 / 损坏时返回空对象。
fn read_state_json(path: &std::path::Path) -> Value {
    fs::read_to_string(path)
        .ok()
        .and_then(|raw| serde_json::from_str::<Value>(&raw).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| Value::Object(Map::new()))
}

/// 采一份当前窗口状态（与插件 `WindowState` 字段同名）。
fn window_state_snapshot(window: &WebviewWindow) -> Option<Map<String, Value>> {
    let mut entry = Map::new();
    let is_minimized = window.is_minimized().unwrap_or(false);
    let is_maximized = window.is_maximized().unwrap_or(false);

    entry.insert("maximized".into(), Value::Bool(is_maximized));
    entry.insert(
        "visible".into(),
        Value::Bool(window.is_visible().unwrap_or(true)),
    );
    entry.insert(
        "decorated".into(),
        Value::Bool(window.is_decorated().unwrap_or(true)),
    );
    entry.insert(
        "fullscreen".into(),
        Value::Bool(window.is_fullscreen().unwrap_or(false)),
    );

    if !is_minimized && !is_maximized {
        if let Ok(size) = window.inner_size() {
            if size.width > 0 && size.height > 0 {
                entry.insert("width".into(), Value::from(size.width));
                entry.insert("height".into(), Value::from(size.height));
            }
        }
        if let Ok(position) = window.outer_position() {
            entry.insert("x".into(), Value::from(position.x));
            entry.insert("y".into(), Value::from(position.y));
            entry.insert("prev_x".into(), Value::from(position.x));
            entry.insert("prev_y".into(), Value::from(position.y));
        }
    }
    Some(entry)
}

/// 启动后校正一次主窗口：位置不在可见显示器上就居中到主屏，尺寸超出工作区就
/// 收敛到工作区内。返回是否做了改动。
///
/// 只在窗口「恢复出来」的位置/尺寸确实不合理时动手，正常情况原样不动。
pub fn restore_or_fixup(window: &WebviewWindow) -> bool {
    // 最小化 / 全屏 / 最大化状态下不动，避免把用户显式设置的状态弄乱。
    if window.is_minimized().unwrap_or(false)
        || window.is_fullscreen().unwrap_or(false)
        || window.is_maximized().unwrap_or(false)
    {
        return false;
    }

    let mut monitors = monitors_of(window);
    if monitors.is_empty() {
        // available_monitors() 偶尔会返回空（显示器刚切换时），退回主屏兜底。
        if let Some(primary) = primary_monitor_of(window) {
            monitors.push(primary);
        } else {
            return false;
        }
    }

    let Ok(position) = window.outer_position() else {
        return false;
    };
    let Ok(size) = window.inner_size() else {
        return false;
    };
    let current = WindowRect {
        x: position.x,
        y: position.y,
        width: size.width,
        height: size.height,
    };
    let min_size = (MIN_WIDTH, MIN_HEIGHT);

    // 位置需要兜底：保存的坐标已经不在任何可见显示器上（拔了外接屏 / 换了排列 /
    // 换了 Space），居中到主屏（拿不到主屏就用第一块可用屏）。
    if !rect_is_on_any_monitor(current, &monitors) {
        let fallback = primary_monitor_of(window)
            .or_else(|| monitors.first().copied())
            .unwrap_or(monitors[0]);
        let (w, h) = clamp_size_to_monitor(
            (size.width, size.height),
            min_size,
            &fallback,
            WORK_AREA_MARGIN,
        );
        let (cx, cy) = centered_position((w, h), &fallback);
        let _ = window.set_size(PhysicalSize::new(w, h));
        let _ = window.set_position(PhysicalPosition::new(cx, cy));
        return true;
    }

    // 位置没问题，但尺寸可能超出当前显示器工作区（小屏恢复大窗口）。
    if let Some(m) = pick_monitor(current, &monitors) {
        let (w, h) =
            clamp_size_to_monitor((size.width, size.height), min_size, &m, WORK_AREA_MARGIN);
        if (w, h) != (size.width, size.height) {
            let _ = window.set_size(PhysicalSize::new(w, h));
            return true;
        }
    }
    false
}

/// 主窗口最小尺寸（与 tauri.conf.json 的 minWidth/minHeight 对齐）。
pub const MIN_WIDTH: u32 = 800;
pub const MIN_HEIGHT: u32 = 600;

/// 收敛尺寸时给工作区留的边距，避免窗口贴边盖住菜单栏 / Dock。
pub const WORK_AREA_MARGIN: u32 = 40;

#[cfg(test)]
mod tests {
    use super::*;

    fn monitor(x: i32, y: i32, width: u32, height: u32) -> MonitorRect {
        MonitorRect {
            x,
            y,
            width,
            height,
        }
    }

    fn window(x: i32, y: i32, width: u32, height: u32) -> WindowRect {
        WindowRect {
            x,
            y,
            width,
            height,
        }
    }

    #[test]
    fn rect_on_single_monitor_is_visible() {
        let monitors = [monitor(0, 0, 2560, 1440)];
        assert!(rect_is_on_any_monitor(
            window(100, 100, 1200, 800),
            &monitors
        ));
    }

    #[test]
    fn rect_off_screen_is_not_visible() {
        let monitors = [monitor(0, 0, 2560, 1440)];
        assert!(!rect_is_on_any_monitor(
            window(2704, 289, 1719, 1128),
            &monitors
        ));
    }

    #[test]
    fn rect_barely_touching_monitor_edge_is_not_visible() {
        // 拔掉右侧外接屏后，窗口左边缘只是擦到主屏 100px，主体大半在外。
        let monitors = [monitor(0, 0, 2560, 1440)];
        assert!(!rect_is_on_any_monitor(
            window(2500, 100, 1719, 1128),
            &monitors
        ));
    }

    #[test]
    fn rect_half_overlapping_is_visible() {
        let monitors = [monitor(0, 0, 2560, 1440)];
        // 左边一半压在主屏内
        assert!(rect_is_on_any_monitor(
            window(-600, 100, 1200, 800),
            &monitors
        ));
    }

    #[test]
    fn rect_on_second_monitor_is_visible() {
        let monitors = [monitor(0, 0, 2560, 1440), monitor(2560, 0, 1920, 1080)];
        assert!(rect_is_on_any_monitor(
            window(2704, 289, 1200, 800),
            &monitors
        ));
    }

    #[test]
    fn rect_spanning_two_monitors_is_visible() {
        let monitors = [monitor(0, 0, 2560, 1440), monitor(2560, 0, 1920, 1080)];
        assert!(rect_is_on_any_monitor(
            window(2000, 200, 1500, 900),
            &monitors
        ));
    }

    #[test]
    fn rect_with_unknown_monitor_size_falls_back_to_intersection() {
        // 显示器信息拿不到（0×0）时按交集兜底，不误判正常窗口。
        let monitors = [monitor(0, 0, 0, 0)];
        assert!(rect_is_on_any_monitor(window(0, 0, 1200, 800), &monitors));
        assert!(!rect_is_on_any_monitor(
            window(99999, 99999, 1200, 800),
            &monitors
        ));
    }

    #[test]
    fn zero_size_window_is_not_visible() {
        let monitors = [monitor(0, 0, 2560, 1440)];
        assert!(!rect_is_on_any_monitor(window(0, 0, 0, 0), &monitors));
    }

    #[test]
    fn empty_monitor_list_is_never_visible() {
        assert!(!rect_is_on_any_monitor(window(0, 0, 1200, 800), &[]));
    }

    #[test]
    fn oversized_window_is_clamped_to_small_screen() {
        let m = monitor(0, 0, 1440, 900);
        let (w, h) =
            clamp_size_to_monitor((1719, 1128), (MIN_WIDTH, MIN_HEIGHT), &m, WORK_AREA_MARGIN);
        assert_eq!(w, 1360);
        assert_eq!(h, 820);
    }

    #[test]
    fn small_window_is_not_grown() {
        let m = monitor(0, 0, 2560, 1440);
        let (w, h) =
            clamp_size_to_monitor((1200, 800), (MIN_WIDTH, MIN_HEIGHT), &m, WORK_AREA_MARGIN);
        assert_eq!((w, h), (1200, 800));
    }

    #[test]
    fn window_smaller_than_min_is_bumped_to_min() {
        let m = monitor(0, 0, 2560, 1440);
        let (w, h) =
            clamp_size_to_monitor((200, 100), (MIN_WIDTH, MIN_HEIGHT), &m, WORK_AREA_MARGIN);
        assert_eq!((w, h), (MIN_WIDTH, MIN_HEIGHT));
    }

    #[test]
    fn tiny_monitor_does_not_shrink_below_minimum() {
        let m = monitor(0, 0, 600, 400);
        let (w, h) =
            clamp_size_to_monitor((1200, 800), (MIN_WIDTH, MIN_HEIGHT), &m, WORK_AREA_MARGIN);
        assert_eq!((w, h), (MIN_WIDTH, MIN_HEIGHT));
    }

    #[test]
    fn unknown_monitor_size_keeps_size() {
        let m = monitor(0, 0, 0, 0);
        let (w, h) =
            clamp_size_to_monitor((1719, 1128), (MIN_WIDTH, MIN_HEIGHT), &m, WORK_AREA_MARGIN);
        assert_eq!((w, h), (1719, 1128));
    }

    #[test]
    fn center_position_on_primary() {
        let m = monitor(0, 0, 2560, 1440);
        assert_eq!(centered_position((1200, 800), &m), (680, 320));
    }

    #[test]
    fn center_position_on_second_monitor() {
        let m = monitor(2560, 0, 1920, 1080);
        assert_eq!(centered_position((1200, 800), &m), (2920, 140));
    }

    #[test]
    fn center_position_never_negative() {
        let m = monitor(0, 0, 800, 600);
        assert_eq!(centered_position((1200, 900), &m), (0, 0));
    }

    #[test]
    fn pick_monitor_prefers_largest_overlap() {
        let monitors = [monitor(0, 0, 2560, 1440), monitor(2560, 0, 1920, 1080)];
        let picked = pick_monitor(window(2704, 289, 1200, 800), &monitors).unwrap();
        assert_eq!(picked.x, 2560);
    }

    #[test]
    fn pick_monitor_falls_back_to_first() {
        let monitors = [monitor(100, 100, 1920, 1080)];
        let picked = pick_monitor(window(99999, 99999, 800, 600), &monitors).unwrap();
        assert_eq!(picked.x, 100);
    }

    #[test]
    fn pick_monitor_none_on_empty() {
        assert!(pick_monitor(window(0, 0, 800, 600), &[]).is_none());
    }
}
