/**
 * 滚动条自动隐藏：未滚动时滑块透明，滚动时显示，停止后延迟隐藏。
 *
 * 只改「滑块画不画得出来」，不改滚动容器的任何几何与滚动行为：
 *   - 滚动条槽位（gutter）始终保留 → 内容宽度恒定，显隐之间**没有布局位移**；
 *   - 滚动仍是浏览器原生行为，监听一律 passive、不 preventDefault → 滚轮 / 触控板 /
 *     键盘（方向键、PageUp/Down）照常工作；滑块只是变透明，滚动条仍是原生部件，
 *     拖动滑块 / 点击轨道的命中区域没有变化。
 *
 * 为什么不用 CSS `transition` 做淡入淡出：`::-webkit-scrollbar-thumb` 的
 * `background-color` 过渡在 Chromium / WebKit 里不生效（实测颜色瞬间跳变），
 * 所以这里只做「显示 / 延迟隐藏」的开关，不做渐隐动画。
 *
 * 为什么不用 `scrollbar-width: none` / `::-webkit-scrollbar { display: none }` 隐藏：
 * 那会连槽位一起收掉，显隐之间内容宽度会跳一个滚动条宽度（布局位移），
 * 而且滑块没有槽位就再也拖不到。透明滑块没有这两个问题。
 *
 * 为什么不换成 Base UI 的 `<ScrollArea>`（它自带 hovering / scrolling 状态）：
 * 那会把原生滚动容器整体替换成自定义滚动条，拖动 / 触控板惯性 / 键盘滚动的
 * 手感都要重新验证，改动面远大于本需求。这里只在原生滚动条上加一层显隐开关。
 *
 * Web 与 Desktop 共用这一份实现（两端都从 `@ethan/shared/lib/scrollbar-autohide`
 * 引入），样式在共享的 `ui/theme-scrollbars.css` 里，两端都已引入该文件。
 *
 * 不覆盖 iframe 内部的滚动：容器的规则只作用于它自己的滚动条，进不了 iframe 文档。
 * 预览面板的 HTML 预览是 `sandbox="allow-scripts"` 的 iframe，内容在 iframe 内滚动、
 * 外层容器并不滚动，所以它的滚动条由 iframe 内的文档决定，不受本功能影响。
 * 不为此向 iframe 注入样式或放宽 sandbox —— 那会削弱预览的隔离。
 *
 * 用法：`const scrollRef = useScrollbarAutoHide<HTMLDivElement>()`，把 `scrollRef`
 * 挂到真实滚动容器上，并给它加 `data-scrollbar-autohide`。样式见
 * `ui/theme-scrollbars.css` 的 `[data-scrollbar-autohide]` 段。
 */
import { useCallback, useRef } from "react";

/** 最后一次滚动之后，滑块再显示多久（ms）。 */
export const SCROLLBAR_HIDE_DELAY_MS = 600;

/** 滚动容器上的标记属性：有它的元素才启用自动隐藏样式。 */
export const SCROLLBAR_AUTOHIDE_ATTR = "data-scrollbar-autohide";

/** 滑块当前是否显示（"true" / "false"），由本模块写入，样式据此上色。 */
export const SCROLLBAR_VISIBLE_ATTR = "data-scrollbar-visible";

/**
 * 滚动条槽位宽度的兜底值（px）：与 theme-scrollbars.css 里的
 * `*::-webkit-scrollbar { width: 6px }` 保持一致。
 *
 * 槽位占不占布局宽度取决于系统设置：macOS「自动显示滚动条」时是浮层式
 * （offsetWidth === clientWidth，量不出宽度），「始终显示」时才占位。
 * 量不出来时按这个值判断「指针在不在滚动条上」。
 */
export const SCROLLBAR_GUTTER_FALLBACK_PX = 6;

/**
 * 指针是否落在滚动容器的纵向滚动条槽位里。
 * 判断依据是「指针 x 落在容器右缘往左一个槽位宽度的范围内」。
 *
 * 滚动条伪元素不吃 `:hover`（实测 `.sc:hover::-webkit-scrollbar-thumb`、
 * `::-webkit-scrollbar:hover`、`::-webkit-scrollbar-thumb:hover` 三种写法在滑块
 * 透明时都不会让它显形），所以「鼠标停在滚动条上准备拖」这件事只能靠 JS 判断：
 * 指针 x 落在容器右缘往左一个槽位宽度的范围内，就算在滚动条上。
 *
 * 局限：靠的是容器自己收到的 pointermove。若滚动条槽位被别的元素盖住，指针事件
 * 到不了容器，这个判断就不会触发。左侧边栏正是这种情况——右缘盖着可拖拽调宽的
 * ResizeHandle（9px 命中区、z-20），侧栏滚动条原本就无法用鼠标直接拖动（改动前
 * 如此）。那里滑块只在滚动时显示（滚轮 / 触控板 / 键盘都会触发），已满足需求；
 * 不为此调整手柄的层级或命中区，以免改变侧栏调宽的行为。
 */
export function isPointerOnScrollbar(
  el: HTMLElement,
  clientX: number,
  clientY?: number,
): boolean {
  const rect = el.getBoundingClientRect();
  const measured = el.offsetWidth - el.clientWidth;
  const gutter = measured > 0 ? measured : SCROLLBAR_GUTTER_FALLBACK_PX;
  if (clientX >= rect.right - gutter) return true;
  // 横向滚动条（对话里的代码块 / 表格）：槽位在容器底缘。
  if (clientY !== undefined) {
    const measuredH = el.offsetHeight - el.clientHeight;
    const gutterH = measuredH > 0 ? measuredH : SCROLLBAR_GUTTER_FALLBACK_PX;
    if (clientY >= rect.bottom - gutterH) return true;
  }
  return false;
}

/**
 * 容器当前是否有可滚动的方向。悬停判定只在真的能滚时生效：内容没溢出时
 * 右缘 / 底缘那 6px 是普通内容区，在那里显示一个滑块会让人误以为能滚。
 */
export function isScrollable(el: HTMLElement): boolean {
  return el.scrollHeight > el.clientHeight || el.scrollWidth > el.clientWidth;
}

/**
 * 滑块显隐状态机：输入「滚动 / 指针停在滚动条上 / 时间流逝」，输出是否该显示滑块。
 * 抽成不依赖 DOM 的纯逻辑，方便单测（jsdom 不做布局，滚不动真实的容器）。
 *
 * 两个显示来源相互独立：
 *   - `scrolling`：滚动中，以及最后一次滚动后的 HIDE_DELAY 内；
 *   - `hovering`：指针停在滚动条槽位上（用户多半正要拖它）。
 * 任一成立就显示。
 */
export function createScrollbarVisibility(now: () => number = () => Date.now()) {
  let lastScrollAt: number | null = null;
  let hovering = false;
  return {
    /** 容器发生了滚动：立即显示，并重新开始计隐藏延时。 */
    scroll() {
      lastScrollAt = now();
    },
    /** 指针进入 / 离开滚动条槽位。 */
    setHovering(value: boolean) {
      hovering = value;
    },
    /**
     * 到点检查：滚动带来的显示已过 HIDE_DELAY 就收掉。
     * 返回当前是否显示，调用方据此同步 DOM。
     */
    tick() {
      if (lastScrollAt !== null && now() - lastScrollAt >= SCROLLBAR_HIDE_DELAY_MS) lastScrollAt = null;
      return this.visible;
    },
    get visible() {
      return hovering || lastScrollAt !== null;
    },
  };
}

export type ScrollbarVisibility = ReturnType<typeof createScrollbarVisibility>;

/** 把监听挂到一个确定的滚动容器上，返回清理函数。 */
function attachAutoHide(el: HTMLElement): () => void {
  const state = createScrollbarVisibility();
  let hideTimer: ReturnType<typeof setTimeout> | null = null;
  let applied: string | null = null;

  const sync = () => {
    const next = state.visible ? "true" : "false";
    if (applied === next) return;
    applied = next;
    el.setAttribute(SCROLLBAR_VISIBLE_ATTR, next);
  };

  const onScroll = () => {
    state.scroll();
    sync();
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      hideTimer = null;
      state.tick();
      sync();
    }, SCROLLBAR_HIDE_DELAY_MS);
  };

  // 指针在容器内移动时，按「是否落在滚动条槽位」切换悬停态。
  // 只在真的能滚动时才算：内容没溢出时右缘那 6px（底缘那 6px）是普通内容区，
  // 在那里显示一个滑块会让人误以为能滚。
  const onPointerMove = (e: PointerEvent) => {
    state.setHovering(isScrollable(el) && isPointerOnScrollbar(el, e.clientX, e.clientY));
    sync();
  };
  const onPointerLeave = () => {
    state.setHovering(false);
    sync();
  };

  sync();
  el.addEventListener("scroll", onScroll, { passive: true });
  el.addEventListener("pointermove", onPointerMove, { passive: true });
  el.addEventListener("pointerleave", onPointerLeave);
  return () => {
    el.removeEventListener("scroll", onScroll);
    el.removeEventListener("pointermove", onPointerMove);
    el.removeEventListener("pointerleave", onPointerLeave);
    if (hideTimer) clearTimeout(hideTimer);
  };
}

/**
 * 给滚动容器挂自动隐藏，返回要挂到容器上的 ref。
 *
 * 返回的是 callback ref 而不是普通 ref：容器不一定是「组件首次提交时就存在」的
 * （例如预览面板在没打开文件时 `return null`，正文区要等文件就位才挂载）。
 * callback ref 在元素真正挂上 / 换成别的元素 / 卸载时都会被调用，监听始终跟着
 * 当前那个 DOM 节点走，不会出现「ref 还是 null 时 effect 跑了一次、之后再没挂上」
 * 的漏挂。
 *
 * 实现要点：
 *   - `scroll` 用 passive 监听，不拦截、不 preventDefault，滚动行为零改动；
 *   - 指针监听同样不 preventDefault：滚动条上的按下 / 拖动仍交给浏览器原生处理；
 *   - 隐藏靠「每次滚动都重置」的单个定时器，滚动期间不反复读写 DOM；
 *   - `data-scrollbar-visible` 只在显隐真的变化时写一次；
 *   - 元素卸载 / 替换时清定时器、摘监听。
 */
export function useScrollbarAutoHide<T extends HTMLElement>(options?: {
  /**
   * 一并接管容器内「嵌套的可滚动后代」（对话正文里的代码块 / 表格等横向滚动容器）。
   *
   * 这类节点由 markdown 渲染结果自动生成，逐个挂 ref 不现实，所以改成事件委托：
   * 祖先容器上监听一次 `scroll`（scroll 不冒泡，但捕获阶段能收到所有后代的），
   * 命中带 `SCROLLBAR_AUTOHIDE_ATTR` 的后代就只驱动它自己的显隐属性。
   * 子元素是否带标记由渲染方决定（data-scrollbar-autohide），本选项只决定「谁来驱动」。
   */
  delegate?: boolean;
}) {
  // 当前挂载的清理函数：ref 回调再次触发（换元素 / 置空）时先清掉上一份。
  const cleanupRef = useRef<(() => void) | null>(null);
  // 每个被委托的后代元素各自的清理函数，祖先卸载 / 换元素时一并摘掉。
  const delegatedRef = useRef<Map<HTMLElement, () => void>>(new Map());
  const delegate = options?.delegate ?? false;
  // React 每次渲染都会重新调用「内联箭头函数」形式的 ref，这里用 useCallback
  // 保住同一个函数身份，避免每次渲染都拆装一遍监听。
  return useCallback((el: T | null) => {
    cleanupRef.current?.();
    cleanupRef.current = null;
    for (const cleanup of delegatedRef.current.values()) cleanup();
    delegatedRef.current.clear();
    if (!el) return;

    const cleanup = attachAutoHide(el);
    if (!delegate) {
      cleanupRef.current = cleanup;
      return;
    }

    const managed = delegatedRef.current;

    // 子树里所有带 data-scrollbar-autohide 的后代接管过来（不含 el 自身）：
    // attachAutoHide 挂载时会把 data-scrollbar-visible 写成 "false"，样式据此
    // 把滑块画成透明 —— 不提前挂的话，首次滚动前滑块仍是默认颜色。
    const attachIfMarked = (node: Element) => {
      if (!(node instanceof HTMLElement) || node === el) return;
      if (!node.hasAttribute(SCROLLBAR_AUTOHIDE_ATTR)) return;
      if (!managed.has(node)) managed.set(node, attachAutoHide(node));
    };
    const attachTree = (root: Element) => {
      if (root instanceof HTMLElement && root !== el) attachIfMarked(root);
      root.querySelectorAll?.(`[${SCROLLBAR_AUTOHIDE_ATTR}]`).forEach((n) => attachIfMarked(n));
    };
    el.querySelectorAll(`[${SCROLLBAR_AUTOHIDE_ATTR}]`).forEach((n) => attachIfMarked(n));

    // 流式输出 / 切会话会不断插进新的 markdown 子树，用 MutationObserver 跟进；
    // 节点被摘掉时连同监听一起清掉，免得 React 卸载后留下悬挂回调。
    const mo = new MutationObserver((records) => {
      for (const rec of records) {
        rec.addedNodes.forEach((n) => {
          if (n instanceof Element) attachTree(n);
        });
        rec.removedNodes.forEach((n) => {
          if (n instanceof HTMLElement && managed.has(n)) {
            managed.get(n)!();
            managed.delete(n);
          }
        });
      }
    });
    mo.observe(el, { childList: true, subtree: true });

    // scroll 不冒泡，但捕获阶段能收到所有后代的滚动；pointermove 由后代自己处理，
    // 指针离开后代（pointerleave 也不冒泡）时这里沿祖先链找到被管理的元素转发离开。
    const findManaged = (target: EventTarget | null): HTMLElement | null => {
      let node: Element | null = target instanceof Element ? target : null;
      while (node && node !== el) {
        if (node instanceof HTMLElement && managed.has(node)) return node;
        node = node.parentElement;
      }
      return null;
    };
    const onScrollCapture = (e: Event) => {
      const target = e.target;
      if (target instanceof Element && target !== el) attachIfMarked(target);
    };
    const onPointerLeaveCapture = (e: Event) => {
      const target = findManaged(e.target);
      if (target) target.dispatchEvent(new Event("pointerleave"));
    };
    el.addEventListener("scroll", onScrollCapture, { capture: true, passive: true });
    el.addEventListener("pointerleave", onPointerLeaveCapture, { capture: true });
    cleanupRef.current = () => {
      cleanup();
      mo.disconnect();
      el.removeEventListener("scroll", onScrollCapture, { capture: true });
      el.removeEventListener("pointerleave", onPointerLeaveCapture, { capture: true });
      for (const c of managed.values()) c();
      managed.clear();
    };
  }, [delegate]);
}
