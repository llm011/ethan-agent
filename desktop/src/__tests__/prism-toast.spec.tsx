import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Toaster, toast } from "@ethan/shared/components/toaster";
import { ToastProvider, useToast } from "@ethan/shared/ui/toast";

afterEach(() => {
  act(() => {
    toast.dismissAll();
  });
  cleanup();
  vi.useRealTimers();
  document.documentElement.classList.remove("dark");
});

describe("Prism Toast 兼容层", () => {
  it("支持 info/success/warning/error 语义与 ARIA 属性", () => {
    render(<Toaster />);

    act(() => {
      toast.info("普通提示");
      toast.success("操作成功");
      toast.warning("需要注意");
    });

    const statuses = screen.getAllByRole("status");
    expect(statuses).toHaveLength(3);
    expect(statuses[0]).toHaveAttribute("data-variant", "info");
    expect(statuses[0]).toHaveAttribute("aria-live", "polite");
    expect(statuses[1]).toHaveAttribute("data-variant", "success");
    expect(statuses[2]).toHaveAttribute("data-variant", "warning");

    act(() => {
      toast.error("发生错误");
    });

    // Toaster 最多同时保留 3 条，旧的 info 被淘汰，error 使用 role="alert"
    expect(screen.queryByText("普通提示")).toBeNull();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveAttribute("data-variant", "danger");
    expect(alert).toHaveAttribute("aria-live", "assertive");
    expect(alert).toHaveTextContent("发生错误");
  });

  it("支持手动关闭、action 按钮与 dismiss/dismissAll", () => {
    const onAction = vi.fn();
    render(<Toaster />);

    let id = "";
    act(() => {
      id = toast.info("可操作通知", {
        description: "补充说明",
        action: (
          <button type="button" onClick={onAction}>
            撤销
          </button>
        ),
      });
    });

    expect(screen.getByText("补充说明")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    expect(onAction).toHaveBeenCalledTimes(1);

    const closeBtn = screen.getByRole("button", { name: /关闭|dismiss/i });
    fireEvent.click(closeBtn);
    expect(screen.queryByText("可操作通知")).toBeNull();

    act(() => {
      id = toast.success("第二条");
    });
    expect(screen.getByText("第二条")).toBeTruthy();
    act(() => {
      toast.dismiss(id);
    });
    expect(screen.queryByText("第二条")).toBeNull();
  });

  it("支持自动消失与悬停暂停", () => {
    vi.useFakeTimers();
    render(<Toaster />);

    act(() => {
      toast.info("定时提示", { duration: 1000 });
    });

    const item = screen.getByRole("status");
    fireEvent.mouseEnter(item);
    expect(item).toHaveAttribute("data-paused", "true");

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.getByText("定时提示")).toBeTruthy();

    fireEvent.mouseLeave(item);
    act(() => {
      vi.advanceTimersByTime(1100);
    });
    expect(screen.queryByText("定时提示")).toBeNull();
  });

  it("useToast 与暗色主题同步正常", () => {
    document.documentElement.classList.add("dark");

    function Demo() {
      const api = useToast();
      return (
        <button type="button" onClick={() => api.toast.success("来自 hook")}>
          触发
        </button>
      );
    }

    render(
      <ToastProvider position="bottom-right">
        <Demo />
      </ToastProvider>
    );

    const region = screen.getByRole("region");
    expect(region).toHaveAttribute("data-prism-theme", "dark");
    expect(region).toHaveAttribute("data-position", "bottom-right");

    fireEvent.click(screen.getByRole("button", { name: "触发" }));
    expect(screen.getByRole("status")).toHaveTextContent("来自 hook");
  });
});
