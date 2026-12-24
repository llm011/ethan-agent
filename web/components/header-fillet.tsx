"use client";

import { useSidebar } from "@/app/layout-shell";

/**
 * 顶部 header 与左侧边栏交界处的外凸圆弧过渡。
 *
 * 布局背景：sidebar 是左侧整列（bg-sidebar + border-r），header 是 main 顶部条。
 * aside 的 border-r 提供圆弧以下的竖线接续，本组件负责转角处的圆弧过渡与 header 段遮盖。
 * P 点 = sidebar border-r 外缘 × header 底线的交界处。
 *
 * 视觉目标：
 *   1. header 与 sidebar 同色融合（header 高度内不出现接缝）；
 *   2. header 底线在 P 点处不直角拐弯，而是经一段圆弧平滑弯向下方的 sidebar 右边缘，
 *      圆弧凸向左上方（半径 12px，圆心在 P 点右下方 12px 处）；
 *   3. 圆弧以下由 aside 的 border-r 接续成完整竖线，圆弧盘 border-l 与该竖线同 x 对接。
 *
 * 实现原理（三个关键点）：
 *   - 融合块：header 左侧 12px 宽、向下延伸 12px 的 bg-sidebar 方块，
 *     为圆弧左上侧提供 sidebar 底色；同时盖住 header border-b 的左端 12px
 *     以及 aside border-r 在 header 区段的 1px，让竖线从圆弧脚下开始。
 *   - 圆弧盘：rounded-tl-full 的 12×12 方块（-left-px + top-full）。
 *     border-radius 会把背景裁剪成"圆心在右下角的四分之一圆盘"：盘内（圆弧右下）
 *     显示内容区背景色，盘外（圆弧左上月牙）透明露出融合块的 sidebar 色；
 *     border-l + border-t 沿圆角弯曲，正是那条可见的弧线。
 *   - 对齐细节：top-full（top:100%）相对 header 的 padding box，即方块顶边恰好与
 *     border-b 完全重叠；-left-px 让圆弧盘的左缘与 sidebar border-r 外缘对齐。
 *
 * 前置条件：
 *   - 使用此组件的 header 必须有 `relative bg-sidebar border-b border-border`；
 *   - main 不能有 overflow-hidden（本组件需要向左溢出 1px 与 sidebar 右边缘对齐）。
 *
 * 仅在桌面端 sidebar 展开时显示。
 */
export function HeaderFillet() {
  const { sidebarOpen } = useSidebar();
  if (!sidebarOpen) return null;

  return (
    <>
      {/* 融合块：盖住 header 底线左端，并为圆弧左上侧提供 sidebar 底色。
          100% = header padding box 高度，+12px 正好延伸到圆弧底部——多盖 1px 会在圆弧脚下
          横着露出一条 sidebar 色小尾巴，转角看起来像没画完。 */}
      <div
        aria-hidden
        className="pointer-events-none absolute -left-px top-0 h-[calc(100%+12px)] w-3 bg-sidebar max-md:hidden"
      />
      {/* 外凸圆弧盘：从 header 底线平滑弯向下方 sidebar 右边缘 */}
      <div
        aria-hidden
        className="pointer-events-none absolute -left-px top-full h-3 w-3 rounded-tl-full border-l border-t border-border bg-background max-md:hidden"
      />
    </>
  );
}
