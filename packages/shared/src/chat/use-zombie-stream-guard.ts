"use client";

import { useEffect, useRef } from "react";
import { shouldReconcileZombieStream } from "./zombie-stream";

/** 本地 streaming 残留多久后允许对账复位。
 *  要大于 SSE 空闲超时（45s）+ 自动重连/拉取定稿页的余量，避免和主自愈链竞争。 */
export const ZOMBIE_STREAM_GRACE_MS = 90_000;
const CHECK_INTERVAL_MS = 5_000;

interface Options {
  streaming: boolean;
  sessionId: string | null;
  /** /poll 的权威 active_sessions 集合（后端 RunManager 全集）。 */
  activeSessionIds: ReadonlySet<string>;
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
  activeSessionIds,
  onReconcile,
}: Options): void {
  const startedAtRef = useRef(0);
  const reconciledRef = useRef(false);
  const activeRef = useRef(activeSessionIds);
  const reconcileRef = useRef(onReconcile);
  activeRef.current = activeSessionIds;
  reconcileRef.current = onReconcile;

  useEffect(() => {
    if (streaming) {
      if (!startedAtRef.current) startedAtRef.current = Date.now();
      reconciledRef.current = false;
    } else {
      startedAtRef.current = 0;
      reconciledRef.current = false;
    }
  }, [streaming, sessionId]);

  useEffect(() => {
    if (!streaming || !sessionId) return;
    const check = () => {
      if (reconciledRef.current) return;
      const now = Date.now();
      if (
        shouldReconcileZombieStream(
          true,
          sessionId,
          activeRef.current,
          startedAtRef.current,
          now,
          ZOMBIE_STREAM_GRACE_MS,
        )
      ) {
        reconciledRef.current = true;
        reconcileRef.current();
      }
    };
    // 立即检查一次（覆盖宽限期已过、集合未再变化的情况），之后定时复查。
    const timer = setInterval(check, CHECK_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [streaming, sessionId]);
}
