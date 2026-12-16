"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export type RecoveryStatus = "waiting" | "recovering" | "completed" | "needs_confirmation" | "cancelled" | "failed";
export interface RecoveryRun {
  message_id: number;
  session_id: string;
  status: RecoveryStatus;
  attempts: number;
  next_retry_at?: number | null;
  last_error?: string | null;
  /** Server hint: only unknown inflight side effects accept an explicit confirmation. */
  confirmable?: boolean;
  channel?: string;
  /** Epoch seconds of the last state change; drives the terminal linger. */
  updated_at?: number | null;
}
export interface RunRecoveryDeps {
  fetchRecoveryRuns: (signal?: AbortSignal) => Promise<{ runs: RecoveryRun[] }>;
  cancelRecoveryRun: (messageId: number) => Promise<{ run: RecoveryRun }>;
  resumeRecoveryRun: (messageId: number, confirmed?: boolean) => Promise<{ run: RecoveryRun }>;
  /** 持久关闭横幅（服务端标记）；缺省时退化为仅本页内存隐藏。 */
  dismissRecoveryRun?: (messageId: number) => Promise<{ run: RecoveryRun }>;
  onUpdate?: () => void;
}
export const isRecoveryPending = (status: RecoveryStatus) =>
  status === "waiting" || status === "recovering" || status === "needs_confirmation";
/** Terminal runs can never change again; the queue keeps returning them forever. */
export const isRecoveryTerminal = (status: RecoveryStatus) =>
  status === "completed" || status === "cancelled";

/** How long a terminal run stays visible before it is dropped from the list. */
export const TERMINAL_LINGER_MS = 5000;

/**
 * A `recovering` row means the recoverer has claimed the run and the task is
 * already executing (the chat shows its own「任务执行中」placeholder). The banner
 * only needs a short confirmation, then gets out of the way. A later status
 * change to needs_confirmation/failed/completed resurfaces the row via the
 * per-status hidden map, so safety-critical outcomes are never lost.
 */
export const RECOVERING_AUTO_HIDE_MS = 8000;

/**
 * A terminal row this much older than "now" is treated as leftover from a previous
 * session and hidden without lingering. Kept far above any plausible clock skew so
 * skew can only ever cost 5s of extra visibility, never the cancel feedback itself.
 */
export const STALE_ON_MOUNT_MS = 60_000;

/** Read-only polling: recovery is owned by the server, never by mounting this hook. */
export function useRunRecovery(sessionId: string | null, deps: RunRecoveryDeps) {
  const depsRef = useRef(deps);
  depsRef.current = deps;
  const scopeRef = useRef<object | null>(null);
  const [snapshot, setSnapshot] = useState<{
    sessionId: string | null; runs: RecoveryRun[]; offline: boolean;
    pending: number[]; errors: Record<number, string>;
  }>({ sessionId: null, runs: [], offline: false, pending: [], errors: {} });
  const mutationRef = useRef(0);
  const pendingRef = useRef(new Set<number>());
  // Terminal runs are re-returned by every poll, so they must be dropped by the
  // client: hide them after a short linger. The hidden entry records *which status*
  // was hidden, so a later status change (a dismissed `failed` that the recoverer
  // retried into `waiting`) surfaces again instead of staying invisible forever.
  const hiddenRef = useRef(new Map<number, RecoveryStatus>());
  // 用户点 X/知道了做的「持久关闭」：本页面周期内即使在途轮询返回也不再加回。
  const dismissedIdsRef = useRef(new Set<number>());
  const lingerRef = useRef(new Map<number, { timer: ReturnType<typeof setTimeout>; status: RecoveryStatus }>());
  // Local first-seen time per message+status. The linger is measured from here, not
  // from the row's server `updated_at`: a client clock a few seconds ahead would
  // otherwise classify a just-cancelled row as "already expired" and hide it on sight,
  // so the user never gets to see that the cancel worked.
  const firstSeenRef = useRef(new Map<number, { at: number; status: RecoveryStatus }>());

  const hide = useCallback((messageId: number, status: RecoveryStatus) => {
    hiddenRef.current.set(messageId, status);
    firstSeenRef.current.delete(messageId);
    setSnapshot(prev => ({ ...prev, runs: prev.runs.filter(run => run.message_id !== messageId) }));
  }, []);

  const applyRuns = useCallback((runs: RecoveryRun[], now = Date.now()) => {
    const isHidden = (run: RecoveryRun) => hiddenRef.current.get(run.message_id) === run.status;
    // 已持久关闭的行：本页面周期内轮询不再加回；唯一例外是新升级的安全确认
    // （服务端已按 updated_at>dismissed_at 判定为「新」并下发，这里放行）。
    const visible = runs.filter(run =>
      !isHidden(run) &&
      !(dismissedIdsRef.current.has(run.message_id) && run.status !== "needs_confirmation"));
    for (const run of visible) {
      const armed = lingerRef.current.get(run.message_id);
      if (run.status === "recovering") {
        // 已在同一轮 recovering 上挂过自动收起定时器：轮询不重置计时。
        if (armed?.status === "recovering") continue;
        if (armed) { clearTimeout(armed.timer); lingerRef.current.delete(run.message_id); }
        const timer = setTimeout(() => {
          lingerRef.current.delete(run.message_id);
          hide(run.message_id, "recovering");
        }, RECOVERING_AUTO_HIDE_MS);
        lingerRef.current.set(run.message_id, { timer, status: "recovering" });
        continue;
      }
      if (!isRecoveryTerminal(run.status)) { firstSeenRef.current.delete(run.message_id); continue; }
      if (lingerRef.current.has(run.message_id)) {
        // A poll can land after a pending row turned terminal but before the action's
        // response set the linger (or with a different status). Without a re-arm the
        // timer left over from the old status would still hide this row on its own
        // schedule, and "cancelled" could never appear at all.
        const armed = lingerRef.current.get(run.message_id);
        if (armed?.status === run.status) continue;
        clearTimeout(armed?.timer);
        lingerRef.current.delete(run.message_id);
      }
      // A status change is a new event: restart the linger from now rather than
      // inheriting the first-seen time of the previous status.
      const seen = firstSeenRef.current.get(run.message_id);
      const seenAt = seen?.status === run.status ? seen.at : now;
      if (seenAt === now) firstSeenRef.current.set(run.message_id, { at: now, status: run.status });
      // `updated_at` only guards the one case the local clock cannot see: a row that
      // was already terminal before this hook mounted (an old cancelled run from a
      // previous session). The threshold is deliberately far wider than any plausible
      // clock skew — when in doubt we show the row, because a stale row that lingers
      // 5s is harmless while hiding a just-cancelled one loses the only feedback.
      const serverMs = typeof run.updated_at === "number" ? run.updated_at * 1000 : null;
      const staleOnMount = serverMs !== null && serverMs < seenAt - STALE_ON_MOUNT_MS;
      const left = staleOnMount ? 0 : TERMINAL_LINGER_MS - (now - seenAt);
      if (left <= 0) { hiddenRef.current.set(run.message_id, run.status); firstSeenRef.current.delete(run.message_id); continue; }
      const timer = setTimeout(() => {
        lingerRef.current.delete(run.message_id);
        hide(run.message_id, run.status);
      }, left);
      lingerRef.current.set(run.message_id, { timer, status: run.status });
    }
    return visible.filter(run => !isHidden(run));
  }, [hide]);

  useEffect(() => {
    const scope = {};
    scopeRef.current = scope;
    pendingRef.current = new Set();
    hiddenRef.current.clear();
    firstSeenRef.current.clear();
    for (const armed of lingerRef.current.values()) clearTimeout(armed.timer);
    lingerRef.current.clear();
    setSnapshot({ sessionId, runs: [], offline: false, pending: [], errors: {} });
    if (!sessionId) return;
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const version = mutationRef.current;
      try {
        const { runs } = await depsRef.current.fetchRecoveryRuns(ac.signal);
        if (scopeRef.current !== scope || ac.signal.aborted) return;
        // A GET started before an action must not resurrect a cancelled queue entry.
        if (version === mutationRef.current) {
          const current = applyRuns(runs.filter(run => run.session_id === sessionId));
          setSnapshot(prev => {
            const ids = new Set(current.map(run => run.message_id));
            const errors: Record<number, string> = {};
            for (const [id, message] of Object.entries(prev.errors)) {
              if (ids.has(Number(id))) errors[Number(id)] = message;
            }
            return { ...prev, runs: current, offline: false, errors };
          });
          // Repeated refresh also covers a terminal update while the SSE still held the list.
          if (current.length) depsRef.current.onUpdate?.();
        }
      } catch {
        if (scopeRef.current !== scope || ac.signal.aborted) return;
        // A connection failure says nothing about the queue: retain the last successful list.
        setSnapshot(prev => ({ ...prev, offline: true }));
      } finally {
        if (scopeRef.current === scope && !ac.signal.aborted) timer = setTimeout(poll, 3000);
      }
    };
    void poll();
    return () => {
      if (scopeRef.current === scope) scopeRef.current = null;
      ac.abort();
      clearTimeout(timer);
      for (const armed of lingerRef.current.values()) clearTimeout(armed.timer);
      lingerRef.current.clear();
    };
  }, [sessionId, applyRuns]);

  const act = useCallback(async (messageId: number, action: "cancel" | "resume") => {
    const scope = scopeRef.current;
    if (!sessionId || !scope || pendingRef.current.has(messageId)) return;
    pendingRef.current.add(messageId);
    mutationRef.current += 1;
    setSnapshot(prev => {
      const errors = { ...prev.errors };
      delete errors[messageId];
      return { ...prev, pending: [...pendingRef.current], errors };
    });
    try {
      const { run } = action === "cancel"
        ? await depsRef.current.cancelRecoveryRun(messageId)
        : await depsRef.current.resumeRecoveryRun(messageId, true);
      if (scopeRef.current !== scope || run.session_id !== sessionId) return;
      // An action that lands in a terminal state starts the linger right away;
      // the next poll would otherwise restore the row with its own timestamp.
      const visible = applyRuns([run]);
      setSnapshot(prev => ({
        ...prev,
        runs: visible.length
          ? prev.runs.map(old => old.message_id === messageId ? run : old)
          : prev.runs.filter(old => old.message_id !== messageId),
      }));
      depsRef.current.onUpdate?.();
    } catch (err) {
      if (scopeRef.current !== scope) return;
      // Keep the failure attached to the row that failed; the next poll must not
      // wipe it, otherwise a rejected "confirm" looks like the click did nothing.
      setSnapshot(prev => ({
        ...prev,
        errors: { ...prev.errors, [messageId]: err instanceof Error ? err.message : "操作失败，请重试" },
      }));
    } finally {
      if (scopeRef.current === scope) {
        mutationRef.current += 1;
        pendingRef.current.delete(messageId);
        setSnapshot(prev => ({ ...prev, pending: [...pendingRef.current] }));
      }
    }
  }, [sessionId, applyRuns]);

  /** Hide the row as it currently stands; a later status change surfaces it again. */
  const dismiss = useCallback((messageId: number) => {
    const armed = lingerRef.current.get(messageId);
    if (armed) { clearTimeout(armed.timer); lingerRef.current.delete(messageId); }
    const current = snapshot.runs.find(run => run.message_id === messageId);
    if (current) hide(messageId, current.status);
    setSnapshot(prev => {
      const errors = { ...prev.errors };
      delete errors[messageId];
      return { ...prev, errors };
    });
  }, [hide, snapshot.runs]);

  /**
   * 持久关闭：优先调后端 /dismiss（刷新、切会话、轮询都不再出现）；
   * 后端不支持（旧版本）时退化为当前页内存隐藏。立即从快照移除。
   */
  const dismissPersistent = useCallback(async (messageId: number) => {
    const armed = lingerRef.current.get(messageId);
    if (armed) { clearTimeout(armed.timer); lingerRef.current.delete(messageId); }
    dismissedIdsRef.current.add(messageId);
    setSnapshot(prev => {
      const errors = { ...prev.errors };
      delete errors[messageId];
      return { ...prev, runs: prev.runs.filter(run => run.message_id !== messageId), errors };
    });
    try {
      await depsRef.current.dismissRecoveryRun?.(messageId);
    } catch {
      // 持久标记失败也不阻塞 UI：本页仍隐藏（下次刷新可能回来，可再点）。
    }
  }, []);

  return {
    runs: snapshot.sessionId === sessionId ? snapshot.runs : [],
    offline: snapshot.sessionId === sessionId && snapshot.offline,
    pending: snapshot.sessionId === sessionId ? snapshot.pending : [],
    errors: snapshot.sessionId === sessionId ? snapshot.errors : {},
    error: snapshot.sessionId === sessionId ? Object.values(snapshot.errors)[0] ?? "" : "",
    cancel: (id: number) => act(id, "cancel"),
    resume: (id: number) => act(id, "resume"),
    dismiss,
    dismissPersistent,
  };
}
