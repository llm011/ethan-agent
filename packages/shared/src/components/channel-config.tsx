"use client";

/**
 * 渠道配置面板（Web / Desktop 共用）。
 *
 * 各端只负责注入 API 函数（URL 拼装方式不同），登录态展示、微信启停、
 * 飞书依赖轮询和重启提示都在这里统一维护，避免两端各写一套再走样。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../ui/card";
import { Badge } from "../ui/badge";
import { ChevronDown, ChevronRight, CheckCircle2, XCircle, Loader2, Power } from "lucide-react";

export interface ChannelInfo {
  id: string;
  name: string;
  enabled: boolean;
  config: Record<string, unknown>;
}

export interface LarkDepsStatus {
  lark_oapi_installed: boolean;
  lark_cli_installed: boolean;
  lark_cli_app_synced: boolean;
  lark_cli_app_matches: boolean;
  installing: boolean;
  last_error: string;
  last_run_at: string;
  installed_by: string;
}

export interface ChannelApi {
  fetchChannels: () => Promise<ChannelInfo[]>;
  patchChannel: (channelId: string, config: Record<string, unknown>) => Promise<void>;
  fetchLarkDepsStatus?: () => Promise<LarkDepsStatus>;
  installLarkDeps?: () => Promise<void>;
  restartServer?: () => Promise<{ ok: boolean; message: string }>;
  getServerUrl?: () => string;
}

const CHANNEL_FIELDS: Record<string, { key: string; label: string; secret?: boolean; placeholder?: string }[]> = {
  lark: [
    { key: "app_id", label: "App ID", placeholder: "cli_xxx" },
    { key: "app_secret", label: "App Secret", secret: true, placeholder: "xxxxxxxx" },
  ],
};

export function ChannelConfigPanel({ api }: { api: ChannelApi }) {
  const [channels, setChannels] = useState<ChannelInfo[]>([]);
  const [expanded, setExpanded] = useState<string | null>("lark");
  const [forms, setForms] = useState<Record<string, Record<string, unknown>>>({});
  const [saving, setSaving] = useState<string | null>(null);
  const [messages, setMessages] = useState<Record<string, { type: "success" | "error"; text: string }>>({});
  const [depsStatus, setDepsStatus] = useState<LarkDepsStatus | null>(null);
  const [restartNeeded, setRestartNeeded] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [restartNotice, setRestartNotice] = useState<{ type: "success" | "error"; text: string } | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const apiRef = useRef(api);
  apiRef.current = api;

  const showMessage = useCallback((channelId: string, type: "success" | "error", text: string, ttl = 4000) => {
    const entry = { type, text };
    setMessages(prev => ({ ...prev, [channelId]: entry }));
    window.setTimeout(() => {
      setMessages(prev => {
        if (prev[channelId] !== entry) return prev;
        const next = { ...prev };
        delete next[channelId];
        return next;
      });
    }, ttl);
  }, []);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  const startPolling = useCallback(() => {
    if (!apiRef.current.fetchLarkDepsStatus) return;
    stopPolling();
    pollRef.current = setInterval(async () => {
      try {
        const s = await apiRef.current.fetchLarkDepsStatus!();
        setDepsStatus(s);
        if (!s.installing) stopPolling();
      } catch { /* ignore */ }
    }, 2000);
  }, [stopPolling]);

  const syncChannels = useCallback(async (): Promise<ChannelInfo[]> => {
    const data = await apiRef.current.fetchChannels();
    setChannels(data);
    const next: Record<string, Record<string, unknown>> = {};
    for (const ch of data) next[ch.id] = { ...ch.config };
    setForms(next);
    return data;
  }, []);

  useEffect(() => {
    syncChannels().catch(() => {});
    const fetchDeps = apiRef.current.fetchLarkDepsStatus;
    if (fetchDeps) {
      fetchDeps().then(setDepsStatus).catch(() => {});
    }
    return () => stopPolling();
  }, [syncChannels, stopPolling]);

  const handleSave = async (ch: ChannelInfo) => {
    const channelId = ch.id;
    const form = forms[channelId] || {};
    if (channelId === "wechat") {
      const loggedIn = Boolean(ch.config.logged_in);
      const desired = Boolean(form.enabled);
      if (desired && !loggedIn) {
        showMessage(channelId, "error", "请先在终端运行 ethan channel add wechat 扫码登录");
        return;
      }
    }
    setSaving(channelId);
    try {
      const payload = channelId === "wechat" ? { enabled: Boolean(form.enabled) } : form;
      await apiRef.current.patchChannel(channelId, payload);
      const updated = await syncChannels();
      if (channelId === "lark") {
        const hasCredentials = Boolean(
          String((updated.find(item => item.id === "lark")?.config.app_id) || "").trim()
          && String((updated.find(item => item.id === "lark")?.config.app_secret) || "").trim()
        );
        if (hasCredentials) {
          showMessage(channelId, "success", "已保存，依赖正在后台安装…");
          startPolling();
        } else {
          showMessage(channelId, "success", "已保存");
        }
      } else {
        showMessage(channelId, "success", "已保存");
        setRestartNeeded(true);
      }
    } catch {
      showMessage(channelId, "error", "保存失败");
    } finally {
      setSaving(null);
    }
  };

  const handleRetryInstall = async () => {
    if (!apiRef.current.installLarkDeps) return;
    try {
      await apiRef.current.installLarkDeps();
      startPolling();
    } catch {
      showMessage("lark", "error", "触发安装失败");
    }
  };

  const handleRestart = async () => {
    if (!apiRef.current.restartServer || !apiRef.current.getServerUrl) return;
    setRestarting(true);
    try {
      await apiRef.current.restartServer();
    } catch {
      // expected - server will disconnect
    }
    const showRestartNotice = (type: "success" | "error", text: string) => {
      setRestartNotice({ type, text });
      window.setTimeout(() => {
        setRestartNotice(prev => (prev?.text === text ? null : prev));
      }, 4000);
    };
    const poll = async () => {
      for (let i = 0; i < 30; i++) {
        await new Promise(r => setTimeout(r, 2000));
        try {
          const res = await fetch(`${apiRef.current.getServerUrl!()}/api/health`);
          if (res.ok) {
            setRestarting(false);
            setRestartNeeded(false);
            showRestartNotice("success", "服务已重启");
            await syncChannels().catch(() => {});
            return;
          }
        } catch {
          // still restarting
        }
      }
      setRestarting(false);
      showRestartNotice("error", "重启超时，请手动检查服务状态");
    };
    void poll();
  };

  const badgeInfo = (ch: ChannelInfo): { label: string; variant: "default" | "secondary" } => {
    if (ch.id === "wechat") {
      if (ch.enabled) return { label: "已连接", variant: "default" };
      if (ch.config.logged_in) return { label: "已登录", variant: "secondary" };
      return { label: "未登录", variant: "secondary" };
    }
    if (ch.id === "lark" && !ch.enabled
      && String(ch.config.app_id || "").trim() && String(ch.config.app_secret || "").trim()) {
      return { label: "已停用", variant: "secondary" };
    }
    return ch.enabled ? { label: "已连接", variant: "default" } : { label: "未配置", variant: "secondary" };
  };

  return (
    <div className="space-y-4">
      {(restartNeeded || restartNotice) && (
        <div className={`sticky top-0 z-10 flex items-center justify-between gap-3 rounded-md border px-4 py-3 shadow-md ${
          restartNotice?.type === "error"
            ? "border-red-400 bg-red-50 dark:border-red-500 dark:bg-red-900/30"
            : "border-orange-400 bg-orange-50 dark:border-orange-500 dark:bg-orange-900/30"
        }`}>
          <span className="text-sm font-medium text-orange-900 dark:text-orange-100">
            {restartNotice ? restartNotice.text : "配置已更新，重启后才会生效"}
          </span>
          {restartNeeded && (
            <Button size="sm" variant="default" onClick={() => void handleRestart()} disabled={restarting}>
              <Power className="h-3 w-3 mr-1" />
              {restarting ? "重启中..." : "重启并生效"}
            </Button>
          )}
        </div>
      )}

      {channels.map(ch => {
        const fields = CHANNEL_FIELDS[ch.id] || [];
        const isOpen = expanded === ch.id;
        const badge = badgeInfo(ch);
        const wechatLoggedIn = Boolean(ch.config.logged_in);
        return (
          <Card key={ch.id} className="border-border/60">
            <CardHeader
              className="cursor-pointer select-none"
              onClick={() => setExpanded(isOpen ? null : ch.id)}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  {isOpen ? <ChevronDown className="h-4 w-4 text-muted-foreground" /> : <ChevronRight className="h-4 w-4 text-muted-foreground" />}
                  <CardTitle className="text-base">{ch.name}</CardTitle>
                  <Badge variant={badge.variant} className="text-[10px]">
                    {badge.label}
                  </Badge>
                </div>
              </div>
              <CardDescription className="ml-7 text-xs">
                {ch.id === "lark"
                  ? "通过 WebSocket 长连接接收飞书消息，无需公网 IP"
                  : ch.id === "wechat"
                    ? "通过微信 iLink 协议连接个人微信，需先在终端扫码登录"
                    : ""}
              </CardDescription>
            </CardHeader>
            {isOpen && (
              <CardContent className="pt-0 ml-7">
                <div className="space-y-3">
                  {fields.map(f => (
                    <div key={f.key} className="grid gap-1.5">
                      <label className="text-xs font-medium text-muted-foreground">{f.label}</label>
                      <Input
                        type={f.secret ? "password" : "text"}
                        placeholder={f.placeholder}
                        value={String(forms[ch.id]?.[f.key] ?? "")}
                        onChange={e => setForms(prev => ({
                          ...prev,
                          [ch.id]: { ...prev[ch.id], [f.key]: e.target.value }
                        }))}
                      />
                    </div>
                  ))}

                  {ch.id === "wechat" && (
                    <div className="space-y-3">
                      <div className="rounded-md border border-border/60 bg-muted/20 p-3 text-xs">
                        <div className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5">
                          <span className="text-muted-foreground">登录状态</span>
                          <span className={wechatLoggedIn ? "text-green-600 dark:text-green-400" : "text-muted-foreground"}>
                            {wechatLoggedIn ? "已登录" : "未登录"}
                          </span>
                          <span className="text-muted-foreground">Bot ID</span>
                          <span className="break-all font-mono text-[11px]">
                            {wechatLoggedIn ? (String(ch.config.bot_id || "") || "（未知）") : "—"}
                          </span>
                        </div>
                      </div>
                      {!wechatLoggedIn && (
                        <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-900/20 dark:text-amber-200">
                          尚未登录微信。请先在终端运行 <code className="font-mono">ethan channel add wechat</code>（或 <code className="font-mono">ethan wechat login</code>）扫码登录；登录成功后会自动启用渠道。
                        </div>
                      )}
                      <label className={`flex items-center gap-2 text-sm ${wechatLoggedIn ? "cursor-pointer" : "cursor-not-allowed text-muted-foreground"}`}>
                        <input
                          type="checkbox"
                          className="accent-primary"
                          disabled={!wechatLoggedIn}
                          checked={Boolean(forms[ch.id]?.enabled)}
                          onChange={e => setForms(prev => ({
                            ...prev,
                            [ch.id]: { ...prev[ch.id], enabled: e.target.checked }
                          }))}
                        />
                        <span>启用微信渠道</span>
                        {!wechatLoggedIn && <span className="text-xs text-muted-foreground">· 需先扫码登录</span>}
                      </label>
                    </div>
                  )}

                  <div className="flex items-center justify-between pt-2">
                    <span className="text-xs text-muted-foreground">
                      {messages[ch.id] && (
                        <span className={messages[ch.id].type === "success" ? "text-green-500" : "text-red-500"}>
                          {messages[ch.id].text}
                        </span>
                      )}
                    </span>
                    <Button size="sm" onClick={() => void handleSave(ch)} disabled={saving === ch.id}>
                      {saving === ch.id ? "保存中..." : "保存"}
                    </Button>
                  </div>

                  {/* 飞书依赖状态展示 */}
                  {ch.id === "lark" && depsStatus && (
                    <div className="mt-3 pt-3 border-t border-border/40 space-y-2">
                      <div className="text-xs font-medium text-muted-foreground">依赖就绪状态</div>
                      <div className="space-y-1.5 text-xs">
                        <DepsRow
                          label="lark-oapi (Python 包)"
                          ok={depsStatus.lark_oapi_installed}
                          installing={depsStatus.installing && !depsStatus.lark_oapi_installed}
                        />
                        <DepsRow
                          label="lark-cli (二进制)"
                          ok={depsStatus.lark_cli_installed}
                          installing={depsStatus.installing && !depsStatus.lark_cli_installed}
                        />
                        <DepsRow
                          label="lark-cli app 同步"
                          ok={depsStatus.lark_cli_app_matches}
                          installing={depsStatus.installing && !depsStatus.lark_cli_app_matches}
                        />
                      </div>
                      {depsStatus.installing && (
                        <div className="flex items-center gap-2 text-xs text-yellow-600">
                          <Loader2 className="h-3 w-3 animate-spin" />
                          正在后台安装…（brew / pip 可能需要 1-3 分钟）
                        </div>
                      )}
                      {!depsStatus.installing && depsStatus.last_error && (
                        <div className="text-xs text-red-500">
                          <div className="font-medium">部分依赖未就绪：</div>
                          <pre className="mt-1 whitespace-pre-wrap text-[10px] text-red-400 max-h-24 overflow-auto">
                            {depsStatus.last_error}
                          </pre>
                          <Button size="sm" variant="outline" className="mt-2 h-6 text-xs" onClick={() => void handleRetryInstall()}>
                            重试安装
                          </Button>
                        </div>
                      )}
                      {!depsStatus.installing && !depsStatus.last_error
                        && depsStatus.lark_oapi_installed && depsStatus.lark_cli_installed
                        && depsStatus.lark_cli_app_matches && (
                          <div className="text-xs text-green-500">
                            ✓ 全部就绪，重启 ethan serve 后将自动建立飞书长连接
                          </div>
                        )}
                    </div>
                  )}
                </div>
              </CardContent>
            )}
          </Card>
        );
      })}
      <Card className="border-dashed border-border/40 bg-muted/10">
        <CardHeader>
          <div className="flex items-center gap-3">
            <ChevronRight className="h-4 w-4 text-muted-foreground/40" />
            <CardTitle className="text-base text-muted-foreground/50">更多渠道即将支持...</CardTitle>
          </div>
          <CardDescription className="ml-7 text-xs text-muted-foreground/40">Telegram、Slack 等</CardDescription>
        </CardHeader>
      </Card>
    </div>
  );
}

function DepsRow({ label, ok, installing }: { label: string; ok: boolean; installing: boolean }) {
  return (
    <div className="flex items-center gap-2">
      {installing ? (
        <Loader2 className="h-3 w-3 animate-spin text-yellow-600" />
      ) : ok ? (
        <CheckCircle2 className="h-3 w-3 text-green-500" />
      ) : (
        <XCircle className="h-3 w-3 text-red-500" />
      )}
      <span className={ok ? "text-foreground" : "text-muted-foreground"}>{label}</span>
    </div>
  );
}
