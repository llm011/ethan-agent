import React from "react";
import { afterEach, describe, it, expect, vi } from "vitest";
import { cleanup, render, fireEvent } from "@testing-library/react";
import { ScrollArea, ScrollBar } from "@ethan/shared/ui/scroll-area";

afterEach(cleanup);

describe("Prism ScrollArea 兼容层", () => {
  it("渲染 Root/Viewport/Scrollbar 并保留 data-slot 与 eth-scroll-area 类", () => {
    const { container } = render(
      <ScrollArea className="max-h-72" aria-label="导入会话列表" keepMounted>
        <div>内容行</div>
      </ScrollArea>,
    );

    const root = container.querySelector('[data-slot="scroll-area"]');
    expect(root).not.toBeNull();
    expect(root?.className).toContain("prism-scroll-area");
    expect(root?.className).toContain("eth-scroll-area");
    expect(root?.className).toContain("max-h-72");

    const viewport = container.querySelector(".prism-scroll-area__viewport");
    expect(viewport).not.toBeNull();
    expect(viewport?.getAttribute("aria-label")).toBe("导入会话列表");
    expect(root?.getAttribute("aria-label")).toBeNull();

    const vBar = container.querySelector('.prism-scroll-area__scrollbar[data-orientation="vertical"]');
    expect(vBar).not.toBeNull();
  });

  it("支持 viewportRef、onScroll、水平/垂直滚动条开关、hover 可见性与 bleed 类", () => {
    const viewportRef = React.createRef<HTMLDivElement>();
    const onScroll = vi.fn();
    const onReachTop = vi.fn();
    const onReachBottom = vi.fn();

    const { container, rerender } = render(
      <ScrollArea
        viewportRef={viewportRef}
        onScroll={onScroll}
        onReachTop={onReachTop}
        onReachBottom={onReachBottom}
        reachThreshold={24}
        horizontalScrollbar
        keepMounted
        scrollbarVisibility="hover"
        className="prism-scroll-area--bleed"
      >
        <div>内容</div>
      </ScrollArea>,
    );

    expect(viewportRef.current).toBeInstanceOf(HTMLDivElement);
    expect(viewportRef.current?.className).toContain("prism-scroll-area__viewport");

    const root = container.querySelector('[data-slot="scroll-area"]');
    expect(root?.className).toContain("prism-scroll-area--bars-hover");
    expect(root?.className).toContain("prism-scroll-area--bleed");

    const hBar = container.querySelector('.prism-scroll-area__scrollbar[data-orientation="horizontal"]');
    expect(hBar).not.toBeNull();

    fireEvent.scroll(viewportRef.current!);
    expect(onScroll).toHaveBeenCalledTimes(1);

    rerender(
      <ScrollArea verticalScrollbar={false} horizontalScrollbar={false}>
        <div>内容</div>
      </ScrollArea>,
    );
    const updatedRoot = container.querySelector('[data-slot="scroll-area"]');
    expect(updatedRoot?.className).toContain("prism-scroll-area--y-off");
    expect(updatedRoot?.className).toContain("prism-scroll-area--x-off");
  });

  it("保留 ScrollBar 导出与复合子组件", () => {
    const { container } = render(
      <ScrollArea.Root>
        <ScrollArea.Viewport>
          <div>复合用法</div>
        </ScrollArea.Viewport>
        <ScrollBar orientation="horizontal" keepMounted />
      </ScrollArea.Root>,
    );

    const bar = container.querySelector('[data-slot="scroll-area-scrollbar"]');
    expect(bar).not.toBeNull();
    expect(bar?.className).toContain("prism-scroll-area__scrollbar--horizontal");
  });
});
