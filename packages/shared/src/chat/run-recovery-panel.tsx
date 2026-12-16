"use client";

import { X } from "lucide-react";
import { isRecoveryPending, isRecoveryTerminal, useRunRecovery, type RecoveryRun, type RecoveryStatus, type RunRecoveryDeps } from "./use-run-recovery";

const labels: Record<RecoveryStatus, string> = {
  waiting: "等待服务恢复",
  recovering: "恢复中",
  completed: "恢复已完成",
  needs_confirmation: "需要确认",
  cancelled: "已取消自动恢复",
  failed: "恢复失败",
};

/**
 * Confirmation only clears unknown inflight side effects. Newer servers send an
 * explicit `confirmable`; older rows fall back to the only confirmable reason.
 */
export const isRecoveryConfirmable = (run: RecoveryRun) => {
  if (run.status !== "needs_confirmation") return false;
  if (typeof run.confirmable === "boolean") return run.confirmable;
  return !run.last_error || run.last_error.startsWith("在途工具");
};

export function RunRecoveryPanel({ sessionId, deps }: { sessionId: string | null; deps: RunRecoveryDeps }) {
  const { runs, offline, pending, errors, error, cancel, resume, dismissPersistent } = useRunRecovery(sessionId, deps);
  if (!sessionId || (!runs.length && !offline)) return null;
  return (
    <section aria-label="持久恢复队列" className="mx-auto w-full max-w-3xl px-4 py-2 text-sm">
      <div className="max-h-48 overflow-y-auto rounded-lg border bg-muted/30 px-3 py-2 space-y-2">
        <p className="text-xs text-muted-foreground">自动恢复由独立恢复器请求，关闭页面也不会停止。</p>
        {offline && <p role="status">连接中断，状态可能已过期（保留上次记录）；连接恢复后自动更新。</p>}
        {runs.map(run => {
          const busy = pending.includes(run.message_id);
          // `failed` is an intermediate state (the recoverer retries when due), so it
          // must NOT auto-expire — but leaving it with no control at all read as
          // "stuck". A manual dismiss only hides the row; retries are unaffected.
          const dismissible = isRecoveryTerminal(run.status) || run.status === "failed";
          // An offline poll says nothing about a row's state; rewriting the label
          // made a cancelled run look like it was still waiting on the service.
          const statusText = labels[run.status] + (offline && isRecoveryPending(run.status) ? "（状态可能已过期）" : "");
          const confirmable = isRecoveryConfirmable(run);
          const rowError = errors[run.message_id];
          return (
            <div key={run.message_id} className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p>消息 #{run.message_id} · <span role="status">{statusText}</span></p>
                {run.attempts > 0 && <p className="text-xs text-muted-foreground">已尝试 {run.attempts} 次</p>}
                {run.status === "waiting" && run.next_retry_at && <p className="text-xs text-muted-foreground">下次重试：{new Date(run.next_retry_at * 1000).toLocaleString()}</p>}
                {confirmable && <p className="text-xs text-muted-foreground">上次中断可能涉及有副作用的操作，请确认后继续。</p>}
                {run.status === "needs_confirmation" && !confirmable && <p className="text-xs text-muted-foreground">此记录不支持「确认继续」，请取消自动恢复；如需继续请手动发送消息。</p>}
                {run.last_error && <p className="text-xs text-muted-foreground break-words">{run.last_error}</p>}
                {rowError && <p role="alert" className="text-xs text-destructive break-words">{rowError}</p>}
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {confirmable && <button type="button" disabled={busy || offline} className="text-primary disabled:opacity-50" onClick={() => void resume(run.message_id)}>确认继续</button>}
                {isRecoveryPending(run.status) && <button type="button" disabled={busy || offline} className="text-muted-foreground hover:text-foreground disabled:opacity-50" onClick={() => void cancel(run.message_id)}>取消自动恢复</button>}
                {dismissible && <button type="button" className="text-muted-foreground hover:text-foreground" onClick={() => void dismissPersistent(run.message_id)}>知道了</button>}
                {/* 兜底关闭：持久隐藏这条提示（服务端标记），绝不取消后台恢复。
                    只有将来产生「新的」安全确认（状态再次翻转）才会重新提醒。 */}
                <button
                  type="button"
                  aria-label="关闭提示"
                  title="关闭提示（不会停止后台恢复）"
                  className="rounded p-0.5 text-muted-foreground/70 hover:bg-foreground/5 hover:text-foreground"
                  onClick={() => void dismissPersistent(run.message_id)}
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          );
        })}
        {error && !runs.some(run => errors[run.message_id]) && <p role="alert" className="text-destructive">{error}</p>}
      </div>
    </section>
  );
}
