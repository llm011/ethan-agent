import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RunRecoveryPanel } from "@ethan/shared/chat/run-recovery-panel";
import { useRunRecovery, TERMINAL_LINGER_MS, type RecoveryRun } from "@ethan/shared/chat/use-run-recovery";

const run = (status: RecoveryRun["status"] = "waiting", session_id = "a"): RecoveryRun => ({
  message_id: 42, session_id, status, attempts: 1,
});
const makeDeps = () => ({
  fetchRecoveryRuns: vi.fn().mockResolvedValue({ runs: [run()] }),
  cancelRecoveryRun: vi.fn().mockResolvedValue({ run: run("cancelled") }),
  resumeRecoveryRun: vi.fn().mockResolvedValue({ run: run("recovering") }),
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

  it("hides a terminal run that already lingered past the window", async () => {
    const deps = makeDeps();
    deps.fetchRecoveryRuns.mockResolvedValue({
      runs: [{ ...run("completed"), updated_at: Date.now() / 1000 - TERMINAL_LINGER_MS / 1000 - 10 }],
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
    // Fresh timestamp on the new status: it must get its own full linger.
    await act(async () => { await vi.advanceTimersByTimeAsync(TERMINAL_LINGER_MS - 1); });
    expect(screen.getByText("恢复已完成")).toBeTruthy();
  });
});
