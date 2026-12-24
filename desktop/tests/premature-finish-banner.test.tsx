import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatStatusBanner } from "@ethan/shared/chat/status-banner";

afterEach(cleanup);

describe("premature-finish UI status semantics (shared banner)", () => {
  it("renders a distinct incomplete banner with a resume action", () => {
    const onResume = vi.fn();
    render(
      <ChatStatusBanner
        status="incomplete"
        error="模型两次只说明将要执行的动作，却没有实际发出工具调用，本轮未完成。"
        onResume={onResume}
      />,
    );
    expect(screen.getByText(/本轮未完成/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /继续执行/ }));
    expect(onResume).toHaveBeenCalledTimes(1);
  });

  it("falls back to the neutral incomplete wording when no error text", () => {
    render(<ChatStatusBanner status="incomplete" />);
    expect(screen.getByText(/没有实际调用工具/)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps interrupted semantics separate from incomplete", () => {
    const { rerender } = render(
      <ChatStatusBanner status="interrupted" error="任务已中断：用户停止" />,
    );
    expect(screen.getByText(/任务已中断/)).toBeTruthy();
    expect(screen.queryByText(/本轮未完成/)).toBeNull();

    rerender(<ChatStatusBanner status="incomplete" />);
    expect(screen.getByText(/本轮未完成/)).toBeTruthy();
    expect(screen.queryByText(/任务已中断/)).toBeNull();
  });

  it("renders nothing for completed/running/unknown status", () => {
    const { container } = render(<ChatStatusBanner status="completed" />);
    expect(container.textContent).toBe("");
  });
});
