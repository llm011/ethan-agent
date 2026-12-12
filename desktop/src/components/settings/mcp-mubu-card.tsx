import { useState, useEffect, useCallback, useRef } from "react";
import { toast } from "@ethan/shared/components/toaster";
import { Button } from "@ethan/shared/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Badge } from "@ethan/shared/ui/badge";
import { ExternalLink, Loader2, Unplug, CheckCircle2, AlertTriangle } from "lucide-react";
import {
  fetchMubuModeStatus, setMubuMode, startMubuMcpAuth, disconnectMubuMcp,
  MubuMode, MubuModeStatus,
} from "@/lib/api";
import { openUrl } from "@/lib/external-link";

/** 授权后轮询 status 的间隔与次数（2s × 90 = 最多等 3 分钟，够用户登录+同意）。 */
const POLL_INTERVAL_MS = 2000;
const POLL_MAX_TRIES = 90;

/** 三条路互斥：两条都开时后端只注册官方 MCP 的工具，所以必须让用户二选一。 */
const MODE_OPTIONS: { value: MubuMode; title: string; desc: string }[] = [
  { value: "off", title: "不使用", desc: "不注册任何幕布工具" },
  { value: "internal", title: "内建接口", desc: "普通会员可用；账号密码写在 .secrets/mubu.env" },
  { value: "mcp", title: "官方 MCP", desc: "需领航员（Max）会员；OAuth 网页授权" },
];

export function MubuMcpCard() {
  const [status, setStatus] = useState<MubuModeStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [error, setError] = useState("");
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 轮询轮次 id：stopPolling() 递增它，正在 await 的旧循环醒来后自行退出
  const pollRun = useRef(0);

  const load = useCallback(async () => {
    try {
      setStatus(await fetchMubuModeStatus());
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
        const s = await fetchMubuModeStatus();
        if (run !== pollRun.current) return;
        setStatus(s);
        if (s.mcp_authorized) {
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

  const changeMode = async (next: MubuMode) => {
    if (status?.mode === next) return;
    setBusy(true);
    setError("");
    stopPolling(); // 换路时别让上一轮的授权轮询继续跑
    try {
      const res = await setMubuMode(next);
      if (!res.ok) {
        setError(res.message);
        toast.error(res.message);
      } else {
        toast.success(res.message);
      }
      await load();
    } catch {
      setError("切换失败");
      toast.error("切换失败");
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
      // 授权页必须走系统浏览器：webview 里直接开会把窗口顶走、用户回不来，
      // 而且授权页通常还要先登录幕布。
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

  const mode: MubuMode = status?.mode ?? "off";
  const authorized = status?.mcp_authorized ?? false;

  const badge = mode === "mcp"
    ? (authorized
        ? <Badge variant="default" className="bg-green-600">已连接</Badge>
        : <Badge variant="secondary">待授权</Badge>)
    : mode === "internal"
      ? (status?.internal_ready
          ? <Badge variant="default" className="bg-green-600">已就绪</Badge>
          : <Badge variant="secondary">缺凭据</Badge>)
      : <Badge variant="outline">未启用</Badge>;

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <CardTitle className="text-base flex items-center gap-2">
              幕布
              {badge}
            </CardTitle>
            <CardDescription>
              读写/搜索你的幕布大纲文档。两条接入路互斥，二选一。
              加密文档不可读，加密文件夹与今日速记文件夹不出现在目录列表。
            </CardDescription>
          </div>
          {(busy || authorizing) && (
            <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground shrink-0" />
          )}
        </div>
      </CardHeader>

      <CardContent className="pt-0 pb-3 space-y-2">
        <p className="text-xs font-medium">连接方式</p>
        <div className="space-y-1.5" role="radiogroup" aria-label="幕布连接方式">
          {MODE_OPTIONS.map(opt => (
            <label
              key={opt.value}
              className="flex items-start gap-2 rounded-md border px-2.5 py-2 cursor-pointer hover:bg-muted/40"
            >
              <input
                type="radio"
                name="mubu-mode"
                value={opt.value}
                checked={mode === opt.value}
                disabled={busy}
                onChange={() => void changeMode(opt.value)}
                className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-primary"
              />
              <span className="space-y-0.5 min-w-0">
                <span className="block text-xs font-medium">{opt.title}</span>
                <span className="block text-[11px] text-muted-foreground">{opt.desc}</span>
              </span>
            </label>
          ))}
        </div>

        {mode === "internal" && (
          <p className="text-[11px] text-muted-foreground">
            {status?.internal_ready
              ? "凭据已就位，mubu_* 工具已注册。"
              : `还没找到凭据，工具暂时不会注册。${status?.internal_hint ?? ""}`}
          </p>
        )}

        {mode === "mcp" && (
          authorized ? (
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-start gap-2 min-w-0">
                <CheckCircle2 className="h-4 w-4 mt-0.5 text-green-600 shrink-0" />
                <div className="space-y-1 min-w-0">
                  <p className="text-xs text-muted-foreground">
                    已授权{status && status.mcp_tools.length > 0
                      ? `，${status.mcp_tools.length} 个工具可用`
                      : "，正在连接 MCP 服务…"}
                  </p>
                  {status && status.mcp_tools.length > 0 && (
                    <p className="text-[11px] text-muted-foreground break-all">
                      {status.mcp_tools.join("、")}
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
          )
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 dark:border-amber-600 dark:bg-amber-900/20 p-2">
            <AlertTriangle className="h-4 w-4 mt-0.5 text-amber-600 dark:text-amber-400 flex-shrink-0" />
            <p className="text-xs text-amber-900 dark:text-amber-200">{error}</p>
          </div>
        )}

        {loading && !status && (
          <p className="text-xs text-muted-foreground">加载中…</p>
        )}
      </CardContent>
    </Card>
  );
}
