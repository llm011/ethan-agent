"use client";

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";

/**
 * 插件启用（可能同步跑 pip/CLI 安装数分钟）期间的可见反馈：
 * 旋转图标 + 「正在安装什么」+ 已等待秒数 + 可折叠的实时安装日志，避免用户以为卡死。
 */
export function PluginInstallStatus({ hint, logs }: { hint?: string; logs?: string[] }) {
  const [seconds, setSeconds] = useState(0);
  const [expanded, setExpanded] = useState(true);
  const logRef = useRef<HTMLPreElement | null>(null);
  const hasLogs = !!logs && logs.length > 0;

  useEffect(() => {
    const started = Date.now();
    const id = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(id);
  }, []);

  // 新日志追加时自动滚到底部，让用户总能看到最新一行。
  useEffect(() => {
    if (expanded && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logs, expanded]);

  return (
    <div
      role="status"
      aria-live="polite"
      className="mt-2 flex items-start gap-2 rounded-md border border-primary/20 bg-primary/5 px-3 py-2 text-xs text-primary"
    >
      <Loader2 className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin" />
      <div className="min-w-0 flex-1">
        <p className="font-medium">正在启用并安装，请稍候…</p>
        {hint && <p className="mt-0.5 break-words text-primary/80">{hint}</p>}
        <div className="mt-0.5 flex items-center gap-2 text-primary/60">
          <p className="tabular-nums">已等待 {seconds}s；安装在后台继续，请勿关闭页面</p>
          {hasLogs && (
            <button
              type="button"
              onClick={() => setExpanded(v => !v)}
              className="shrink-0 underline underline-offset-2 hover:text-primary"
            >
              {expanded ? "收起日志" : "展开日志"}
            </button>
          )}
        </div>
        {hasLogs && expanded && (
          <pre
            ref={logRef}
            className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-background/70 px-2 py-1.5 font-mono text-[11px] leading-relaxed text-foreground/80"
          >
            {logs!.join("\n")}
          </pre>
        )}
      </div>
    </div>
  );
}
