/**
 * 僵尸 streaming 对账判定（两端共用，纯函数便于单测）。
 *
 * 背景：本地 `streaming=true` 可能因 SSE 半死挂起、发送前置步骤抛错等原因残留，
 * 而服务端 run 早已结束。/poll 每 3s 给出 RunManager 的权威 active_sessions
 * （后端已改为直接读 RunManager 全集，不再受 recent-50 会话切片限制），
 * 据此判断是否应当复位本地 streaming。
 *
 * 判定必须同时满足：
 *  1. 本地确实在 streaming，且已持续超过 graceMs——给正常长任务、SSE 空闲超时
 *     （45s）后的自动重连/定稿链留足时间，避免与主修复路径竞争；
 *  2. 当前会话不在服务端活跃集合里——RunManager 明确没有未完成 run。
 *
 * 注意：本判定只用于「兜底复位 UI 状态」，不调用 /stop，不取消服务端 run。
 */
export function shouldReconcileZombieStream(
  streaming: boolean,
  sessionId: string,
  activeSessionIds: ReadonlySet<string>,
  streamingStartedAt: number,
  now: number,
  graceMs: number,
): boolean {
  if (!streaming || !sessionId) return false;
  if (!streamingStartedAt || now - streamingStartedAt < graceMs) return false;
  return !activeSessionIds.has(sessionId);
}
