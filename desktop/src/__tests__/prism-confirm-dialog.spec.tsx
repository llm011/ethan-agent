import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { Button } from "@ethan/shared/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@ethan/shared/ui/dialog";

afterEach(() => {
  cleanup();
  document.querySelectorAll("[data-ethan-alert-portal]").forEach((el) => el.remove());
});

function ControlledHarness({
  nested = false,
  title,
  onCancel,
}: {
  nested?: boolean;
  title?: string;
  onCancel?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [outerOpen, setOuterOpen] = useState(nested);
  const cancel = () => {
    onCancel?.();
    setOpen(false);
  };
  const confirm = () => setOpen(false);

  const confirmDialog = (
    <ConfirmDialog
      open={open}
      title={title}
      description="确定要删除这个对话吗？"
      confirmLabel="删除"
      cancelLabel="取消"
      destructive
      onConfirm={confirm}
      onCancel={cancel}
    />
  );

  return (
    <>
      <Button data-testid="open-confirm" onClick={() => setOpen(true)}>
        打开确认
      </Button>
      <Dialog open={outerOpen} onOpenChange={setOuterOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>外层 Dialog</DialogTitle>
          </DialogHeader>
          {nested ? (
            <>
              <Button data-testid="open-nested-confirm" onClick={() => setOpen(true)}>
                打开嵌套确认
              </Button>
              {confirmDialog}
            </>
          ) : (
            <p>外层内容</p>
          )}
          <DialogFooter>
            <Button onClick={() => setOuterOpen(false)}>关闭外层</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {!nested && confirmDialog}
    </>
  );
}

describe("Prism AlertDialog 确认框", () => {
  it("保留标题、描述、确认/取消按钮和危险态", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ConfirmDialog
        open
        title="删除对话"
        description="确定要删除这个对话吗？"
        confirmLabel="删除"
        cancelLabel="取消"
        destructive
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());
    const popup = document.querySelector(".prism-alert-dialog") as HTMLElement;
    expect(popup.getAttribute("role")).toBe("alertdialog");
    expect(popup.getAttribute("data-tone")).toBe("danger");
    expect(screen.getByText("删除对话")).toBeTruthy();
    expect(screen.getByText("确定要删除这个对话吗？")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    expect(onConfirm).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("非危险确认使用 default tone，省略 title 时保留旧默认名称", async () => {
    render(
      <ConfirmDialog
        open
        description="需要普通确认"
        destructive={false}
        onConfirm={() => {}}
        onCancel={() => {}}
      />,
    );
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());
    const popup = document.querySelector(".prism-alert-dialog") as HTMLElement;
    expect(popup.getAttribute("data-tone")).toBe("default");
    const titleId = popup.getAttribute("aria-labelledby");
    expect(titleId).toBeTruthy();
    expect(document.getElementById(titleId!)?.textContent).toBe("确认操作");
  });

  it("Esc 和遮罩各只触发一次取消，受控关闭后卸载", async () => {
    const onCancel = vi.fn();
    render(<ControlledHarness onCancel={onCancel} />);
    fireEvent.click(screen.getByTestId("open-confirm"));
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());

    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).toBeNull());
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(document.querySelector("[data-ethan-alert-portal] .prism-alert-dialog")).toBeNull();

    fireEvent.click(screen.getByTestId("open-confirm"));
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());
    fireEvent.click(document.querySelector(".prism-dialog-backdrop")!);
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).toBeNull());
    expect(onCancel).toHaveBeenCalledTimes(2);
  });

  it("初始焦点落在弹窗内且不在危险确认按钮（Tab 循环由真实浏览器验收）", async () => {
    render(<ControlledHarness />);
    const trigger = screen.getByTestId("open-confirm");
    trigger.focus();
    fireEvent.click(trigger);
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());

    const popup = document.querySelector(".prism-alert-dialog") as HTMLElement;
    const deleteButton = screen.getByRole("button", { name: "删除" });
    await waitFor(() => expect(popup.contains(document.activeElement)).toBe(true));
    expect(document.activeElement).not.toBe(deleteButton);
  });

  it("取消后焦点回到打开确认框的触发控件", async () => {
    render(<ControlledHarness />);
    const trigger = screen.getByTestId("open-confirm");
    trigger.focus();
    fireEvent.click(trigger);
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).not.toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });

  it("从已打开的 Dialog 进入确认框时仍有独立 alertdialog 并可返回", async () => {
    const onCancel = vi.fn();
    render(<ControlledHarness nested onCancel={onCancel} />);
    await waitFor(() => expect(screen.getByText("外层 Dialog")).toBeTruthy());

    const nestedTrigger = screen.getByTestId("open-nested-confirm");
    nestedTrigger.focus();
    fireEvent.click(nestedTrigger);
    const alertPopup = await waitFor(() => {
      const popup = document.querySelector(".prism-alert-dialog");
      expect(popup).not.toBeNull();
      return popup as HTMLElement;
    });
    expect(document.querySelector(".prism-dialog-popup")).toBeTruthy();

    const cancelButton = [...alertPopup.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "取消",
    );
    expect(cancelButton).toBeTruthy();
    fireEvent.click(cancelButton!);
    await waitFor(() => expect(document.querySelector(".prism-alert-dialog")).toBeNull());
    expect(onCancel).toHaveBeenCalledOnce();
    expect(screen.getByText("外层 Dialog")).toBeTruthy();
    expect(document.querySelector(".prism-dialog-popup")).toBeTruthy();
  });
});
