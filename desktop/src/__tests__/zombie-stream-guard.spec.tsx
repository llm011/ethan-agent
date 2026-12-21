import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useZombieStreamGuard, ZOMBIE_STREAM_GRACE_MS } from "@ethan/shared/chat/use-zombie-stream-guard";

it("ignores missing or stale poll evidence and never cancels a replacement stream", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(2026, 0, 1));
  const authoritativeActivePoll = { current: null as { ids: ReadonlySet<string>; requestedAt: number } | null };
  const streamOwner = { current: new AbortController() };
  const onReconcile = vi.fn();
  const props = { streaming: true, sessionId: "s1", authoritativeActivePoll, streamOwner, onReconcile };
  const hook = renderHook((options) => useZombieStreamGuard(options), { initialProps: props });
  const tick = (ms: number) => act(() => vi.advanceTimersByTime(ms));
  try {
    tick(ZOMBIE_STREAM_GRACE_MS);
    expect(onReconcile).not.toHaveBeenCalled();
    authoritativeActivePoll.current = { ids: new Set(), requestedAt: Date.now() - 30_000 };
    tick(5_000);
    expect(onReconcile).not.toHaveBeenCalled();
    streamOwner.current = new AbortController();
    authoritativeActivePoll.current = { ids: new Set(), requestedAt: Date.now() };
    tick(5_000);
    expect(onReconcile).not.toHaveBeenCalled();
    hook.rerender(props);
    tick(ZOMBIE_STREAM_GRACE_MS);
    authoritativeActivePoll.current = { ids: new Set(), requestedAt: Date.now() };
    tick(5_000);
    expect(onReconcile).toHaveBeenCalledTimes(1);
  } finally {
    hook.unmount();
    vi.useRealTimers();
  }
});
