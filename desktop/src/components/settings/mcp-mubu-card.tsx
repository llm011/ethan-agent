import { useState, useEffect, useCallback, useRef } from "react";
import { toast } from "@ethan/shared/components/toaster";
import { Button } from "@ethan/shared/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Badge } from "@ethan/shared/ui/badge";
import { ExternalLink, Loader2, Unplug, CheckCircle2, AlertTriangle } from "lucide-react";
import {
  fetchMubuMcpStatus, startMubuMcpAuth, disconnectMubuMcp,
  addPlugin, removePlugin,
  MubuMcpStatus,
} from "@/lib/api";
import { openUrl } from "@/lib/external-link";

/** 授权后轮询 status 的间隔与次数（2s × 90 = 最多等 3 分钟，够用户登录+同意）。 */
const POLL_INTERVAL_MS = 2000;
const POLL_MAX_TRIES = 90;

export function MubuMcpCard() {
  const [status, setStatus] = useState<MubuMcpStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [error, setError] = useState("");
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 轮询轮次 id：stopPolling() 递增它，正在 await 的旧循环醒来后自行退出
  const pollRun = useRef(0);

  const load = useCallback(async () => {
    try {
      setStatus(await fetchMubuMcpStatus());
    } catch {
      // 后端没起或路由不存在：卡片照常渲染，只是显示未知
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  // 组件卸载时停掉轮询
  useEffect(() => () => {
    pollRun.current += 1;
    if (pollTimer.current) clearTimeout(pollTimer.current);
  }, []);

  // 回跳落地后 URL 上会带 ?mubu=ok / ?mubu_error=xxx，读一次即清
  useEffect(() => {
    if (typeof window === "undefined") return;
    const url = new URL(window.location.href);
    const err = url.searchParams.get("mubu_error");
    const ok = url.searchParams.get("mubu");
    if (!err && !ok) return;
    if (err) {
      setError(err === "auth_failed" ? "幕布授权失败或已取消，请重试" : `幕布授权出错：${err}`);
      toast.error("幕布授权失败");
    } else {
      toast.success("幕布授权成功");
    }
    url.searchParams.delete("mubu_error");
    url.searchParams.delete("mubu");
    window.history.replaceState({}, "", url.toString());
    void load();
  }, [load]);

  const stopPolling = useCallback(() => {
    // 递增 run id：正在 await 的轮询循环醒来后自己退出（clearTimeout 只能取消
    // 还没到的那一次，已经在 fetch 里的那次挡不住）。
    pollRun.current += 1;
    if (pollTimer.current) {
      clearTimeout(pollTimer.current);
      pollTimer.current = null;
    }
    setAuthorizing(false);
  }, []);

  const pollUntilAuthorized = useCallback(async () => {
    const run = ++pollRun.current;
    for (let i = 0; i < POLL_MAX_TRIES; i++) {
      await new Promise(r => { pollTimer.current = setTimeout(r, POLL_INTERVAL_MS); });
      if (run !== pollRun.current) return; // 被 stopPolling / 重新发起取消
      try {
        const s = await fetchMubuMcpStatus();
        if (run !== pollRun.current) return;
        setStatus(s);
        if (s.authorized) {
          toast.success("幕布已连接");
          stopPolling();
          return;
        }
      } catch {
        // 轮询期间的瞬时失败忽略，继续等
      }
    }
    if (run === pollRun.current) {
      setError("等待授权超时，请确认已在浏览器里完成幕布登录与同意");
      stopPolling();
    }
  }, [stopPolling]);

  const toggle = async (next: boolean) => {
    setBusy(true);
    setError("");
    stopPolling(); // 关开关时别让上一轮的轮询继续跑
    try {
      const res = next ? await addPlugin("mubu") : await removePlugin("mubu");
      if (!res.ok) {
        setError(res.message);
        toast.error(res.message);
      } else {
        toast.success(res.message);
      }
      await load();
    } catch {
      setError("操作失败");
      toast.error("操作失败");
    } finally {
      setBusy(false);
    }
  };

  const startAuth = async () => {
    setBusy(true);
    setError("");
    stopPolling(); // 重复点「去授权」只保留最新一轮
    try {
      const res = await startMubuMcpAuth();
      if (!res.ok || !res.authorize_url) {
        setError(res.message || "发起授权失败");
        toast.error(res.message || "发起授权失败");
        return;
      }
      // 授权页必须走系统浏览器：桌面端 webview 里直接打开会被顶走、无法返回，
      // 而且用户可能需要先在浏览器里登录幕布。
      await openUrl(res.authorize_url);
      setAuthorizing(true);
      void pollUntilAuthorized();
    } catch {
      setError("发起授权失败");
      toast.error("发起授权失败");
    } finally {
      setBusy(false);
    }
  };

  const disconnect = async () => {
    setBusy(true);
    setError("");
    stopPolling();
    try {
      const res = await disconnectMubuMcp();
      toast.success(res.message);
      await load();
    } catch {
      setError("断开失败");
      toast.error("断开失败");
    } finally {
      setBusy(false);
    }
  };

  const enabled = status?.enabled ?? false;
  const authorized = status?.authorized ?? false;

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <CardTitle className="text-base flex items-center gap-2">
              幕布 MCP
              {authorized && enabled ? (
                <Badge variant="default" className="bg-green-600">已连接</Badge>
              ) : enabled ? (
                <Badge variant="secondary">待授权</Badge>
              ) : (
                <Badge variant="outline">已关闭</Badge>
              )}
            </CardTitle>
            <CardDescription>
              读写/搜索你的幕布大纲文档。需幕布领航员会员；OAuth 网页授权，
              令牌只存本机 ~/.ethan/.secrets/，不写 config.yaml。
              加密文档不可读，加密文件夹与今日速记文件夹不出现在目录列表。
            </CardDescription>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {(busy || authorizing) && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
            <button
              onClick={() => void toggle(!enabled)}
              disabled={busy}
              role="switch"
              aria-checked={enabled}
              aria-label="幕布 MCP 开关"
              className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${enabled ? "bg-primary" : "bg-muted"}`}
            >
              <span
                className={`inline-block h-4 w-4 transform rounded-full bg-background transition-transform ${enabled ? "translate-x-4" : "translate-x-0.5"}`}
              />
            </button>
          </div>
        </div>
      </CardHeader>

      {enabled && (
        <CardContent className="pt-0 pb-3 space-y-2">
          {authorized ? (
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-start gap-2 min-w-0">
                <CheckCircle2 className="h-4 w-4 mt-0.5 text-green-600 shrink-0" />
                <div className="space-y-1 min-w-0">
                  <p className="text-xs text-muted-foreground">
                    已授权{status && status.tools.length > 0
                      ? `，${status.tools.length} 个工具可用`
                      : "，正在连接 MCP 服务…"}
                  </p>
                  {status && status.tools.length > 0 && (
                    <p className="text-[11px] text-muted-foreground break-all">
                      {status.tools.join("、")}
                    </p>
                  )}
                </div>
              </div>
              <Button variant="ghost" size="sm" onClick={disconnect} disabled={busy}>
                <Unplug className="h-4 w-4 mr-1" />
                断开授权
              </Button>
            </div>
          ) : (
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs text-muted-foreground">
                {authorizing
                  ? "请在浏览器里完成幕布登录与授权，完成后这里会自动变成「已连接」。"
                  : "还没授权。点「去授权」会在浏览器打开幕布授权页。"}
              </p>
              <Button variant="outline" size="sm" onClick={startAuth} disabled={busy}>
                <ExternalLink className="h-4 w-4 mr-1" />
                {authorizing ? "等待授权…" : "去授权"}
              </Button>
            </div>
          )}

          {error && (
            <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 dark:border-amber-600 dark:bg-amber-900/20 p-2">
              <AlertTriangle className="h-4 w-4 mt-0.5 text-amber-600 dark:text-amber-400 flex-shrink-0" />
              <p className="text-xs text-amber-900 dark:text-amber-200">{error}</p>
            </div>
          )}
        </CardContent>
      )}

      {loading && !status && (
        <CardContent className="pt-0 pb-3">
          <p className="text-xs text-muted-foreground">加载中…</p>
        </CardContent>
      )}
    </Card>
  );
}
