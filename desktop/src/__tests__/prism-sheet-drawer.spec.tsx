import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@ethan/shared/ui/sheet";

afterEach(() => {
  cleanup();
  document.documentElement.classList.remove("dark");
});

describe("Prism Sheet / Drawer 兼容层", () => {
  it("渲染复合插槽、data-slot 与可访问名称", async () => {
    render(
      <Sheet defaultOpen>
        <SheetTrigger>打开抽屉</SheetTrigger>
        <SheetContent side="right" className="w-[520px] p-0">
          <SheetHeader>
            <SheetTitle>会话预览</SheetTitle>
            <SheetDescription>查看历史对话详情</SheetDescription>
          </SheetHeader>
          <div>正文内容</div>
          <SheetFooter>
            <SheetClose>完成</SheetClose>
          </SheetFooter>
        </SheetContent>
      </Sheet>
    );

    const dialog = await screen.findByRole("dialog", { name: "会话预览" });
    expect(dialog).toHaveAttribute("data-slot", "sheet-content");
    expect(dialog).toHaveAttribute("data-side", "right");
    expect(dialog.className).toContain("prism-drawer-popup");
    expect(dialog.className).toContain("w-[520px]");
    expect(dialog.className).toContain("p-0");
    expect(dialog).toHaveAttribute("data-prism-theme", "light");

    expect(screen.getByText("查看历史对话详情")).toHaveAttribute(
      "data-slot",
      "sheet-description"
    );
    expect(dialog.querySelector("[data-slot='sheet-header']")).toBeTruthy();
    expect(dialog.querySelector("[data-slot='sheet-footer']")).toBeTruthy();
    expect(dialog.querySelector("[data-slot='sheet-close']")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Close" })).toBeTruthy();
  });

  it("支持 left / bottom / top 方向与 showCloseButton=false", async () => {
    const { rerender } = render(
      <Sheet open>
        <SheetContent side="left" showCloseButton={false} aria-label="左侧导航">
          <div>左侧</div>
        </SheetContent>
      </Sheet>
    );

    let dialog = await screen.findByRole("dialog", { name: "左侧导航" });
    expect(dialog).toHaveAttribute("data-side", "left");
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();

    rerender(
      <Sheet open>
        <SheetContent side="bottom" aria-label="底部面板">
          <div>底部</div>
        </SheetContent>
      </Sheet>
    );
    dialog = await screen.findByRole("dialog", { name: "底部面板" });
    expect(dialog).toHaveAttribute("data-side", "bottom");
  });

  it("支持关闭按钮、Esc 关闭并同步暗色主题", async () => {
    document.documentElement.classList.add("dark");
    const onOpenChange = vi.fn();

    render(
      <Sheet open onOpenChange={onOpenChange}>
        <SheetContent side="right">
          <SheetHeader>
            <SheetTitle>详情抽屉</SheetTitle>
          </SheetHeader>
        </SheetContent>
      </Sheet>
    );

    const dialog = await screen.findByRole("dialog", { name: "详情抽屉" });
    await waitFor(() => {
      expect(dialog).toHaveAttribute("data-prism-theme", "dark");
    });

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => {
      expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything());
    });

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(onOpenChange.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
  });
});
