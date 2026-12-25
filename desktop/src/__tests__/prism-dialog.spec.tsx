import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Button } from "@ethan/shared/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@ethan/shared/ui/dialog";

afterEach(() => {
  cleanup();
  document.querySelectorAll("[data-ethan-prism-portal]").forEach((el) => el.remove());
});

function OpenDialog({
  open = true,
  onOpenChange,
  className,
  showCloseButton,
  title = "确认操作",
  description = "说明文字",
}: {
  open?: boolean;
  onOpenChange?: (open: boolean, details?: unknown) => void;
  className?: string;
  showCloseButton?: boolean;
  title?: string;
  description?: string;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={className} showCloseButton={showCloseButton}>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <p>正文</p>
        <DialogFooter>
          <Button variant="outline">取消</Button>
          <Button>确认</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

describe("Prism Dialog 兼容层", () => {
  it("保留复合插槽、data-slot、页脚和可访问名称", async () => {
    render(<OpenDialog />);
    await waitFor(() => expect(document.querySelector(".prism-dialog-popup")).not.toBeNull());

    const popup = document.querySelector(".prism-dialog-popup") as HTMLElement;
    const titleId = popup.getAttribute("aria-labelledby");
    expect(titleId).toBeTruthy();
    expect(document.getElementById(titleId!)?.textContent).toBe("确认操作");
    expect(screen.getByText("正文").closest(".prism-dialog__body")).not.toBeNull();

    const footer = document.querySelector("[data-slot='dialog-footer']");
    expect(footer).not.toBeNull();
    expect(footer?.textContent).toContain("取消");
    expect(footer?.textContent).toContain("确认");
    expect(document.querySelector("[data-slot='dialog-content'] [data-slot='dialog-footer']")).toBeTruthy();
  });

  it("className 和关闭按钮状态落到各自 popup", async () => {
    render(<OpenDialog className="max-w-md" showCloseButton={false} />);
    await waitFor(() => expect(document.querySelector(".prism-dialog-popup")).not.toBeNull());
    const popup = document.querySelector(".prism-dialog-popup") as HTMLElement;
    expect(popup).toHaveClass("max-w-md");
    expect(popup).toHaveAttribute("data-hide-close");
  });

  it("无标题对话框保留 aria-label 且关闭后卸载", async () => {
    const onOpenChange = vi.fn();
    const { rerender } = render(
      <Dialog open onOpenChange={onOpenChange}>
        <DialogContent showCloseButton={false} aria-label="图片预览">
          <p>图片</p>
        </DialogContent>
      </Dialog>,
    );
    await waitFor(() => expect(document.querySelector(".prism-dialog-popup")).not.toBeNull());
    const popup = document.querySelector(".prism-dialog-popup") as HTMLElement;
    expect(popup.getAttribute("aria-label")).toBe("图片预览");
    expect(popup.getAttribute("aria-labelledby")).toBeNull();

    rerender(
      <Dialog open={false} onOpenChange={onOpenChange}>
        <DialogContent showCloseButton={false} aria-label="图片预览">
          <p>图片</p>
        </DialogContent>
      </Dialog>,
    );
    await waitFor(() => expect(document.querySelector(".prism-dialog-popup")).toBeNull());
  });

  it("点击关闭请求 onOpenChange(false)，Escape 由 Base UI 处理", async () => {
    const onOpenChange = vi.fn();
    render(<OpenDialog onOpenChange={onOpenChange} />);
    await waitFor(() => expect(document.querySelector(".prism-dialog-popup")).not.toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything());
  });
});
