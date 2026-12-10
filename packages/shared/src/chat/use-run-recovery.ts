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
  channel?: string;
}
export interface RunRecoveryDeps {
  fetchRecoveryRuns: (signal?: AbortSignal) => Promise<{ runs: RecoveryRun[] }>;
  cancelRecoveryRun: (messageId: number) => Promise<{ run: RecoveryRun }>;
  resumeRecoveryRun: (messageId: number, confirmed?: boolean) => Promise<{ run: RecoveryRun }>;
  onUpdate?: () => void;
}
export const isRecoveryPending = (status: RecoveryStatus) =>
  status === "waiting" || status === "recovering" || status === "needs_confirmation";

/** Read-only polling: recovery is owned by the server, never by mounting this hook. */
export function useRunRecovery(sessionId: string | null, deps: RunRecoveryDeps) {
  const depsRef = useRef(deps);
  depsRef.current = deps;
  const scopeRef = useRef<object | null>(null);
  const [snapshot, setSnapshot] = useState<{
    sessionId: string | null; runs: RecoveryRun[]; offline: boolean;
    pending: number[]; error: string;
  }>({ sessionId: null, runs: [], offline: false, pending: [], error: "" });
  const mutationRef = useRef(0);
  const pendingRef = useRef(new Set<number>());

  useEffect(() => {
    const scope = {};
    scopeRef.current = scope;
    pendingRef.current = new Set();
    setSnapshot({ sessionId, runs: [], offline: false, pending: [], error: "" });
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
          const current = runs.filter(run => run.session_id === sessionId);
          setSnapshot(prev => ({ ...prev, runs: current, offline: false }));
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
    };
  }, [sessionId]);

  const act = useCallback(async (messageId: number, action: "cancel" | "resume") => {
    const scope = scopeRef.current;
    if (!sessionId || !scope || pendingRef.current.has(messageId)) return;
    pendingRef.current.add(messageId);
    mutationRef.current += 1;
    setSnapshot(prev => ({ ...prev, pending: [...pendingRef.current], error: "" }));
    try {
      const { run } = action === "cancel"
        ? await depsRef.current.cancelRecoveryRun(messageId)
        : await depsRef.current.resumeRecoveryRun(messageId, true);
      if (scopeRef.current !== scope || run.session_id !== sessionId) return;
      setSnapshot(prev => ({ ...prev, runs: prev.runs.map(old => old.message_id === messageId ? run : old) }));
      depsRef.current.onUpdate?.();
    } catch (err) {
      if (scopeRef.current !== scope) return;
      setSnapshot(prev => ({ ...prev, error: err instanceof Error ? err.message : "操作失败，请重试" }));
    } finally {
      if (scopeRef.current === scope) {
        mutationRef.current += 1;
        pendingRef.current.delete(messageId);
        setSnapshot(prev => ({ ...prev, pending: [...pendingRef.current] }));
      }
    }
  }, [sessionId]);

  return {
    runs: snapshot.sessionId === sessionId ? snapshot.runs : [],
    offline: snapshot.sessionId === sessionId && snapshot.offline,
    pending: snapshot.sessionId === sessionId ? snapshot.pending : [],
    error: snapshot.sessionId === sessionId ? snapshot.error : "",
    cancel: (id: number) => act(id, "cancel"),
    resume: (id: number) => act(id, "resume"),
  };
}
