import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RunRecoveryPanel, isRecoveryConfirmable } from "@ethan/shared/chat/run-recovery-panel";
import { useRunRecovery, STALE_ON_MOUNT_MS, TERMINAL_LINGER_MS, RECOVERING_AUTO_HIDE_MS, type RecoveryRun } from "@ethan/shared/chat/use-run-recovery";

const run = (status: RecoveryRun["status"] = "waiting", session_id = "a"): RecoveryRun => ({
  message_id: 42, session_id, status, attempts: 1,
});
const makeDeps = () => ({
  fetchRecoveryRuns: vi.fn().mockResolvedValue({ runs: [run()] }),
  cancelRecoveryRun: vi.fn().mockResolvedValue({ run: run("cancelled") }),
  resumeRecoveryRun: vi.fn().mockResolvedValue({ run: run("recovering") }),
  dismissRecoveryRun: vi.fn().mockResolvedValue({ run: run("cancelled") }),
  onUpdate: vi.fn(),
});
const flush = async () => { await act(async () => { await Promise.resolve(); }); };
const tick = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(3000); }); };
beforeEach(() => vi.useFakeTimers());
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe("persistent recovery (shared by Web/Desktop)", () => {
  it("only reads on mount and filters the current session", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run(), { ...run("recovering", "b"), message_id: 43 }] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText(/消息 #42/)).toBeTruthy();
    expect(screen.queryByText(/消息 #43/)).toBeNull();
    expect(deps.cancelRecoveryRun).not.toHaveBeenCalled();
    expect(deps.resumeRecoveryRun).not.toHaveBeenCalled();
  });

  it("retains the queue on disconnect and updates after reconnect", async () => {
    const deps = makeDeps();
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    deps.fetchRecoveryRuns.mockRejectedValueOnce(new Error("offline"));
    await tick();
    expect(screen.getByText(/消息 #42/)).toBeTruthy();
    expect(screen.getByText(/连接恢复后自动更新/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "取消自动恢复" }) as HTMLButtonElement).disabled).toBe(true);
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("completed")] });
    await tick();
    expect(screen.getByText("恢复已完成")).toBeTruthy();
    expect(screen.queryByText(/连接恢复后自动更新/)).toBeNull();
    expect(screen.queryByRole("button", { name: "取消自动恢复" })).toBeNull();
    expect(deps.onUpdate).toHaveBeenCalled();
  });

  it("cancels recovering explicitly and preserves state when cancellation fails", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("recovering")] });
    deps.cancelRecoveryRun.mockRejectedValueOnce(new Error("cancel unavailable"));
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "取消自动恢复" }));
    await flush();
    expect(screen.getByRole("alert").textContent).toBe("cancel unavailable");
    expect(screen.getByText("恢复中")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "取消自动恢复" }));
    await flush();
    expect(deps.cancelRecoveryRun).toHaveBeenLastCalledWith(42);
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
  });

  it("requires an explicit click for confirmation and deduplicates rapid clicks", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("needs_confirmation")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("需要确认")).toBeTruthy();
    expect(deps.resumeRecoveryRun).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "确认继续" }));
    fireEvent.click(screen.getByRole("button", { name: "确认继续" }));
    await flush();
    expect(deps.resumeRecoveryRun).toHaveBeenCalledExactlyOnceWith(42, true);
    expect(screen.getByText("恢复中")).toBeTruthy();
  });

  it("ignores a previous session's in-flight response", async () => {
    const deps = makeDeps();
    let resolve!: (value: { runs: RecoveryRun[] }) => void;
    deps.fetchRecoveryRuns.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    const { result, rerender } = renderHook(({ sid }) => useRunRecovery(sid, deps), { initialProps: { sid: "a" } });
    rerender({ sid: "b" });
    await flush();
    await act(async () => resolve({ runs: [run()] }));
    expect(result.current.runs).toEqual([]);
  });

  it("does not let a stale GET resurrect a cancelled entry", async () => {
    const deps = makeDeps();
    let resolve!: (value: { runs: RecoveryRun[] }) => void;
    const { result } = renderHook(() => useRunRecovery("a", deps));
    await flush();
    deps.fetchRecoveryRuns.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    await tick();
    await act(async () => { await result.current.cancel(42); });
    await act(async () => resolve({ runs: [run()] }));
    expect(result.current.runs[0].status).toBe("cancelled");
  });

  it("shows offline waiting even before the first successful poll and stops after unmount", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockRejectedValue(new Error("offline"));
    const { unmount } = render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText(/连接恢复后自动更新/)).toBeTruthy();
    unmount();
    await tick();
    expect(deps.fetchRecoveryRuns).toHaveBeenCalledTimes(1);
  });

  it.each(["completed", "failed", "cancelled"] as const)("has no automatic actions for %s", async status => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run(status)] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.queryByRole("button", { name: /确认继续|取消自动恢复/ })).toBeNull();
    expect(deps.resumeRecoveryRun).not.toHaveBeenCalled();
    expect(deps.cancelRecoveryRun).not.toHaveBeenCalled();
  });

  it("keeps a terminal run for a moment, then drops it even though polls still return it", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("cancelled")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS - 1); });
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2); });
    expect(screen.queryByText("已取消自动恢复")).toBeNull();
    // The server never deletes terminal rows: the next poll must not resurrect it.
    await tick();
    expect(screen.queryByText("已取消自动恢复")).toBeNull();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("hides a terminal run that was already stale when the panel mounted", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({
      runs: [{ ...run("completed"), updated_at: Date.now() / 1000 - STALE_ON_MOUNT_MS / 1000 - 10 }],
    });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("dismisses a terminal run on click and never brings it back", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("cancelled")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "知道了" }));
    await flush();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    await tick();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("drops a run right after cancelling it locally, without waiting for a poll", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("needs_confirmation")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "取消自动恢复" }));
    await flush();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS + 1); });
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("keeps the real status label while offline instead of rewriting it", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("cancelled")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    deps.fetchRecoveryRuns.mockRejectedValueOnce(new Error("offline"));
    await tick();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
    expect(screen.queryByText("等待服务恢复")).toBeNull();
    expect(screen.getByText(/状态可能已过期/)).toBeTruthy();
  });

  it("marks a pending run as possibly stale while offline", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("waiting")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    deps.fetchRecoveryRuns.mockRejectedValueOnce(new Error("offline"));
    await tick();
    expect(screen.getByText(/等待服务恢复（状态可能已过期）/)).toBeTruthy();
  });

  it("does not linger a run that is still pending", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("waiting")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS * 3); });
    expect(screen.getByText("等待服务恢复")).toBeTruthy();
  });

  it("re-arms the linger when a row turns terminal between polls", async () => {
    // A poll can deliver "completed" after an earlier poll armed a timer for a
    // different terminal status; the stale timer must not hide the new status early.
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("cancelled")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("completed")] });
    await tick();
    expect(screen.getByText("恢复已完成")).toBeTruthy();
    // The status changed, so the linger restarts from here.
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS - 1); });
    expect(screen.getByText("恢复已完成")).toBeTruthy();
  });

  it("shows a just-cancelled run even when the client clock is ahead of the server", async () => {
    // Review finding: measuring the linger from the server's updated_at made a row
    // vanish on sight whenever the local clock ran a few seconds fast.
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({
      runs: [{ ...run("cancelled"), updated_at: Date.now() / 1000 - 30 }],  // 30s: within skew, not stale
    });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
  });

  it("shows a just-cancelled run when the server clock is ahead of the client", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({
      runs: [{ ...run("cancelled"), updated_at: Date.now() / 1000 + 3600 }],
    });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("已取消自动恢复")).toBeTruthy();
  });

  it("lets a failed run be dismissed by hand and keeps it out of later polls", async () => {
    // `failed` is an intermediate state the recoverer retries when due, so it must
    // never auto-expire — but it still needs a way out.
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("failed")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("恢复失败")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS * 4); });
    expect(screen.getByText("恢复失败")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "知道了" }));
    await flush();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    await tick();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("shows confirm only for confirmable rows and inline error feedback otherwise", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({
      runs: [
        { ...run("needs_confirmation"), message_id: 42, confirmable: true, last_error: "在途工具执行结果未知，可能已有副作用；请先核实，禁止自动重放" },
        { ...run("needs_confirmation"), message_id: 43, confirmable: false, last_error: "会话已有后续消息，旧目标不能自动续跑" },
      ],
    });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getAllByRole("button", { name: "确认继续" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "取消自动恢复" })).toHaveLength(2);
    expect(screen.getByText("此记录不支持「确认继续」，请取消自动恢复；如需继续请手动发送消息。")).toBeTruthy();
    expect(screen.getByText("会话已有后续消息，旧目标不能自动续跑")).toBeTruthy();
    // The fallback for older servers matches the backend rule.
    expect(isRecoveryConfirmable({ ...run("needs_confirmation"), last_error: "在途工具未知" })).toBe(true);
    expect(isRecoveryConfirmable({ ...run("needs_confirmation"), last_error: "缺少有效运行检查点" })).toBe(false);
    expect(isRecoveryConfirmable({ ...run("waiting") })).toBe(false);
  });

  it("keeps a rejected confirmation error on the row and survives a poll", async () => {
    const deps = makeDeps();
    const row = { ...run("needs_confirmation"), confirmable: true, last_error: "在途工具执行结果未知" };
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [row] });
    deps.resumeRecoveryRun.mockRejectedValueOnce(new Error("恢复租约已过期，上一恢复是否已执行未知；请核实后手动发送消息"));
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "确认继续" }));
    await flush();
    expect(screen.getByRole("alert").textContent).toBe("恢复租约已过期，上一恢复是否已执行未知；请核实后手动发送消息");
    await tick();
    expect(screen.getByRole("alert").textContent).toBe("恢复租约已过期，上一恢复是否已执行未知；请核实后手动发送消息");
    // A successful retry clears the old error.
    deps.resumeRecoveryRun.mockResolvedValueOnce({ run: { ...row, status: "recovering" } });
    fireEvent.click(screen.getByRole("button", { name: "确认继续" }));
    await flush();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("恢复中")).toBeTruthy();
  });

  it("clears a row error when the row disappears", async () => {
    const deps = makeDeps();
    const row = { ...run("needs_confirmation"), confirmable: false, last_error: "会话已有后续消息，旧目标不能自动续跑" };
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [row] });
    deps.cancelRecoveryRun.mockRejectedValueOnce(new Error("cancel unavailable"));
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "取消自动恢复" }));
    await flush();
    expect(screen.getByRole("alert").textContent).toBe("cancel unavailable");
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [] });
    await tick();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("persists dismissal across ordinary status changes but resurfaces a new confirmation", async () => {
    // 用户明确要求「知道了 / X」必须真的关掉：failed 被恢复器重试成 waiting、
    // 或转 cancelled/completed，都不能再把横幅顶出来（真机 #56626 的问题）。
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("failed")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "知道了" }));
    await flush();
    expect(deps.dismissRecoveryRun).toHaveBeenCalledWith(42);
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    for (const status of ["waiting", "recovering", "cancelled", "completed"] as const) {
      deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run(status)] });
      await tick();
      expect(screen.queryByText(/消息 #42/)).toBeNull();
    }
    // 唯一例外：该任务之后产生「新的」安全确认，必须重新提醒。
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("needs_confirmation")] });
    await tick();
    expect(screen.getByText("需要确认")).toBeTruthy();
  });

  it("auto-dismisses a recovering row after a short confirmation, but not while still fresh", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("recovering")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    expect(screen.getByText("恢复中")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(RECOVERING_AUTO_HIDE_MS - 1); });
    expect(screen.getByText(/消息 #42/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2); });
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("resurfaces an auto-hidden recovering row when it turns into needs_confirmation", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("recovering")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    await act(async () => { await vi.advanceTimersByTimeAsync(RECOVERING_AUTO_HIDE_MS + 1); });
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    // 恢复中发现需要确认（租约过期/副作用未知）：新状态必须重新浮出。
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("needs_confirmation")] });
    await tick();
    expect(screen.getByText("需要确认")).toBeTruthy();
    expect(screen.getByRole("button", { name: "确认继续" })).toBeTruthy();
  });

  it("provides a non-destructive close (X) on a recovering row that never cancels recovery", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("recovering")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    const close = screen.getByRole("button", { name: "关闭提示" });
    expect(close).toBeTruthy();
    fireEvent.click(close);
    await flush();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    // 关闭提示绝不能调用取消接口：后台恢复照常进行。
    expect(deps.cancelRecoveryRun).not.toHaveBeenCalled();
    // 后续轮询仍是 recovering 时不复活（同状态已隐藏）。
    await tick();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
  });

  it("X close is available on a waiting row and hides it without cancelling", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({ runs: [run("waiting")] });
    render(<RunRecoveryPanel sessionId="a" deps={deps} />);
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "关闭提示" }));
    await flush();
    expect(screen.queryByText(/消息 #42/)).toBeNull();
    expect(deps.cancelRecoveryRun).not.toHaveBeenCalled();
  });
});
