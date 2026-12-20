"use client";
import { useState, useEffect, useCallback } from "react";
import { Button } from "@ethan/shared/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Badge } from "@ethan/shared/ui/badge";
import { Loader2, Settings, Power, AlertTriangle } from "lucide-react";
import { fetchLarkAgentxStatus, enableLarkAgentx, disableLarkAgentx, installLarkAgentx, fetchLarkAgentxInstallStatus, LarkAgentxStatus } from "@/lib/api";
import { PluginInstallStatus } from "@ethan/shared/components/plugin-install-status";
import { useRouter } from "next/navigation";

export function LarkAgentxCard({ onChanged }: { onChanged?: () => void }) {
  const [status, setStatus] = useState<LarkAgentxStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [installLogs, setInstallLogs] = useState<string[]>([]);
  const [error, setError] = useState("");
  const router = useRouter();

  const load = useCallback(async () => {
    try { setStatus(await fetchLarkAgentxStatus()); setError(""); }
    catch (e) { setError(e instanceof Error ? e.message : "状态加载失败"); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    if (!busy || typeof fetchLarkAgentxInstallStatus !== "function") return;
    let cancelled = false;
    const poll = async () => {
      try {
        const snapshot = await fetchLarkAgentxInstallStatus();
        if (!cancelled && Array.isArray(snapshot.logs)) setInstallLogs(snapshot.logs);
      } catch { /* 状态轮询失败不影响主操作 */ }
    };
    void poll();
    const timer = window.setInterval(poll, 800);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [busy]);

  const goSettings = () => {
    router.push("/settings/larkagentx");
    onChanged?.();
  };

  const handleToggle = async () => {
    if (!status) return;
    setBusy("toggle"); setInstallLogs([]); setError("");
    try {
      if (status.enabled) {
        setStatus(await disableLarkAgentx());
      } else {
        if (!status.installed) await installLarkAgentx();
        setStatus(await enableLarkAgentx());
      }
      onChanged?.();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
      await load();
    } finally { setBusy(""); }
  };

  if (loading) return <Card><CardContent className="p-4 text-sm text-muted-foreground flex items-center gap-2"><Loader2 className="h-4 w-4 animate-spin" />加载 LarkAgentX…</CardContent></Card>;

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle className="text-base flex items-center gap-2">LarkAgentX
              {status?.enabled && <Badge variant={status.runtime === "running" ? "default" : "secondary"}>{status.runtime === "running" ? "运行中" : "已启用"}</Badge>}
            </CardTitle>
            <CardDescription>通过个人飞书/Lark 网页会话收发消息，由受限 Ethan 只读桥接回复；仅向当前 profile 投放 Skill。非官方协议，存在账号风控风险。</CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            {status?.enabled && <Button size="sm" variant="outline" onClick={goSettings}><Settings className="h-3.5 w-3.5" />打开设置</Button>}
            <Button size="sm" variant={status?.enabled ? "outline" : "default"} disabled={busy !== ""} onClick={() => void handleToggle()}>
              {busy === "toggle" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Power className="h-3.5 w-3.5" />}
              {status?.enabled ? "停用" : status?.installed ? "启用" : "安装并启用"}
            </Button>
          </div>
        </div>
      </CardHeader>
      {busy === "toggle" && (
        <CardContent className="pt-0 pb-0">
          <PluginInstallStatus logs={installLogs} />
        </CardContent>
      )}
      {(error || status?.error) && (
        <CardContent className="pt-0 pb-0">
          <div className="flex gap-2 rounded-md border border-amber-300 bg-amber-50 dark:border-amber-600 dark:bg-amber-900/20 p-3 text-xs text-amber-900 dark:text-amber-200">
            <AlertTriangle className="h-4 w-4 shrink-0" />{error || status?.error}
          </div>
        </CardContent>
      )}
    </Card>
  );
}
