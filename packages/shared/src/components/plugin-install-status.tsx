"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

/**
 * 插件启用（可能同步跑 pip/CLI 安装数分钟）期间的可见反馈：
 * 旋转图标 + 「正在安装什么」+ 已等待秒数，避免用户以为卡死。
 */
export function PluginInstallStatus({ hint }: { hint?: string }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const id = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(id);
  }, []);
  return (
    <div
      role="status"
      aria-live="polite"
      className="mt-2 flex items-start gap-2 rounded-md border border-primary/20 bg-primary/5 px-3 py-2 text-xs text-primary"
    >
      <Loader2 className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin" />
      <div className="min-w-0">
        <p className="font-medium">正在启用并安装，请稍候…</p>
        {hint && <p className="mt-0.5 break-words text-primary/80">{hint}</p>}
        <p className="mt-0.5 tabular-nums text-primary/60">已等待 {seconds}s；安装在后台继续，请勿关闭页面</p>
      </div>
    </div>
  );
}
