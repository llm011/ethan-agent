"use client";

import { useEffect, useRef } from "react";
import { ACTIVE_POLL_MAX_AGE_MS } from "./use-live-sessions";
import { shouldReconcileZombieStream } from "./zombie-stream";

/** 本地 streaming 残留多久后允许对账复位。
 *  要大于 SSE 空闲超时（45s）+ 自动重连/拉取定稿页的余量，避免和主自愈链竞争。 */
export const ZOMBIE_STREAM_GRACE_MS = 90_000;
const CHECK_INTERVAL_MS = 5_000;

interface Options {
  streaming: boolean;
  sessionId: string | null;
  /** /poll 的权威 active_sessions 集合（后端 RunManager 全集）。 */
  authoritativeActivePoll: { readonly current: { ids: ReadonlySet<string>; requestedAt: number } | null };
  streamOwner: { readonly current: AbortController | null };
  /** 命中僵尸判定时执行：abort 挂起的流 + 拉取服务端定稿 + 复位 streaming。 */
  onReconcile: () => void;
}

/**
 * 僵尸 streaming 兜底对账（web / desktop 共用）。
 *
 * 主修复是 parseSSE 的读空闲超时（45s）→ 既有重连/定稿链自愈；本 hook 是
 * 纵深兜底，覆盖任何「本地 streaming=true 但服务端 run 已结束」的漏网路径
 * （未知挂起点、旧版本残留等）。只在超过宽限期且服务端权威集合确认不活跃时
 * 触发一次；onReconcile 由各端实现，负责 abort + 强制刷新 + 复位。
 */
export function useZombieStreamGuard({
  streaming,
  sessionId,
  authoritativeActivePoll,
  streamOwner,
  onReconcile,
}: Options): void {
  const reconcileRef = useRef(onReconcile);
  useEffect(() => { reconcileRef.current = onReconcile; }, [onReconcile]);

  const owner = streamOwner.current;
  useEffect(() => {
    if (!streaming || !sessionId || !owner) return;
    const startedAt = Date.now();
    let reconciled = false;
    const check = () => {
      if (reconciled || document.hidden || streamOwner.current !== owner) return;
      const now = Date.now();
      const poll = authoritativeActivePoll.current;
      if (!poll || poll.requestedAt < startedAt || now - poll.requestedAt > ACTIVE_POLL_MAX_AGE_MS) return;
      if (
        shouldReconcileZombieStream(
          true,
          sessionId,
          poll.ids,
          startedAt,
          now,
          ZOMBIE_STREAM_GRACE_MS,
        )
      ) {
        reconciled = true;
        reconcileRef.current();
      }
    };
    // 立即检查一次（覆盖宽限期已过、集合未再变化的情况），之后定时复查。
    const timer = setInterval(check, CHECK_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [streaming, sessionId, owner, streamOwner, authoritativeActivePoll]);
}
