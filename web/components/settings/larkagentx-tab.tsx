"use client";
import { useState, useEffect, useCallback, useRef, useId } from "react";
import { Button } from "@ethan/shared/ui/button"
import { Checkbox } from "@ethan/shared/ui/checkbox";
import { Input } from "@ethan/shared/ui/input";
import { Textarea } from "@ethan/shared/ui/textarea";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Badge } from "@ethan/shared/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@ethan/shared/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@ethan/shared/ui/select";
import { PluginInstallStatus } from "@ethan/shared/components/plugin-install-status";
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw, QrCode, Trash2, Play, Square, RotateCw, Brain } from "lucide-react";
import {
  fetchLarkAgentxStatus, fetchLarkAgentxSettings, updateLarkAgentxSettings,
  installLarkAgentx, enableLarkAgentx, disableLarkAgentx, restartLarkAgentxRuntime,
  fetchLarkAgentxInstallStatus,
  fetchLarkAgentxAccounts, addLarkAgentxQr, fetchLarkAgentxLoginStatus, cancelLarkAgentxLogin,
  larkAgentxAccountAction, deleteLarkAgentxAccount, fetchLarkAgentxMemory,
  addLarkAgentxMemory, updateLarkAgentxMemory, deleteLarkAgentxMemory,
  LarkAgentxStatus, LarkAgentxSettings, LarkAgentxAccount, LarkAgentxLoginSnapshot, LarkAgentxMemory,
} from "@/lib/api";

const DEFAULT_SETTINGS: LarkAgentxSettings = {
  region: "feishu", web_port: 8765, backend: "ethan", model: "", workdir: "",
  timeout_seconds: 7200, system_prompt: "", context_scope: "anchor", mark_read: true,
  reply_in_topic: true, reply_mode: "direct", reply_signature: "", ack_reaction: false,
  deny_reply: "", memory_enabled: false, memory_review_at: "00:00", trigger_prefix: "",
  trigger_chat_types: [], include_chats: [], exclude_chats: [], include_senders: [],
  exclude_senders: [], keywords: [], group_at_only: false, dm_enabled: true, self_chat_enabled: false,
};

const REGION_OPTIONS = [
  { value: "feishu", label: "飞书（feishu）" },
  { value: "lark", label: "Lark（lark）" },
] as const;
const BACKEND_OPTIONS = [
  { value: "ethan", label: "Ethan 原生（受限只读桥接）" },
  { value: "none", label: "仅入库（不回复）" },
] as const;
const CONTEXT_SCOPE_OPTIONS = [
  { value: "anchor", label: "话题/锚点（anchor）" },
  { value: "chat", label: "会话（chat）" },
  { value: "global", label: "全局（global）" },
] as const;
const REPLY_MODE_OPTIONS = [
  { value: "direct", label: "直接发送" },
  { value: "quote", label: "引用原消息" },
  { value: "thread", label: "开话题（私聊退回引用）" },
] as const;

function SettingSelect<T extends string>({ value, onChange, options, ariaLabel }: {
  value: T;
  onChange: (value: T) => void;
  options: readonly { value: T; label: string }[];
  ariaLabel: string;
}) {
  return (
    <Select value={value} items={options} onValueChange={(v) => { if (v != null) onChange(v as T); }}>
      <SelectTrigger aria-label={ariaLabel} className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function parseList(text: string): string[] {
  return text.split(/[\n,，]/).map((s) => s.trim()).filter(Boolean).slice(0, 200);
}

function ToggleRow({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex items-start gap-2 text-sm">
      <Checkbox
        id={id}
        className="mt-1 shrink-0"
        checked={checked}
        onCheckedChange={onChange}
      />
      <label htmlFor={id} className="cursor-pointer">
        <span className="font-medium block">{label}</span>
        {hint && <span className="block text-xs text-muted-foreground">{hint}</span>}
      </label>
    </div>
  );
}

function AccountsSection({ status }: { status: LarkAgentxStatus }) {
  const [accounts, setAccounts] = useState<LarkAgentxAccount[]>([]);
  const [region, setRegion] = useState<"feishu" | "lark">("feishu");
  const [login, setLogin] = useState<LarkAgentxLoginSnapshot | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<LarkAgentxAccount | null>(null);
  const [memoryAccount, setMemoryAccount] = useState<LarkAgentxAccount | null>(null);
  const [memory, setMemory] = useState<LarkAgentxMemory | null>(null);
  const [memoryText, setMemoryText] = useState("");
  const [editing, setEditing] = useState<{ index: number; text: string } | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const activeAccountRef = useRef<string>("");

  const loadAccounts = useCallback(async () => {
    if (!status.enabled || status.runtime !== "running") return;
    try {
      setAccounts(await fetchLarkAgentxAccounts());
    } catch (e) {
      setError(e instanceof Error ? e.message : "账号列表加载失败");
    }
  }, [status.enabled, status.runtime]);

  useEffect(() => { void loadAccounts(); }, [loadAccounts]);

  const stopPolling = useCallback(() => {
    if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; }
  }, []);

  const startPolling = useCallback((accountId: string) => {
    stopPolling();
    activeAccountRef.current = accountId;
    const tick = async () => {
      try {
        const snap = await fetchLarkAgentxLoginStatus(accountId);
        if (activeAccountRef.current !== accountId) return;
        setLogin(snap);
        if (snap.state === "success") {
          stopPolling();
          activeAccountRef.current = "";
          setMsg("登录成功，账号已添加并自动启动监听；首次启动会补收最近 24 小时历史消息（仅入库，不自动回复）");
          setLogin(null);
          void loadAccounts();
        } else if (snap.state === "failed") {
          stopPolling();
          activeAccountRef.current = "";
          setError(snap.message || "扫码登录失败");
          void loadAccounts();
        }
      } catch (e) {
        if (activeAccountRef.current === accountId) {
          stopPolling();
          setError(e instanceof Error ? e.message : "登录状态查询失败");
        }
      }
    };
    void tick();
    pollRef.current = setInterval(() => { void tick(); }, 2000);
  }, [loadAccounts, stopPolling]);

  useEffect(() => () => {
    stopPolling();
    const accountId = activeAccountRef.current;
    activeAccountRef.current = "";
    if (accountId) { void cancelLarkAgentxLogin(accountId).catch(() => undefined); }
  }, [stopPolling]);

  const resetLogin = useCallback(async () => {
    stopPolling();
    const accountId = login?.account_id || activeAccountRef.current;
    activeAccountRef.current = "";
    setLogin(null);
    if (accountId) {
      try { await cancelLarkAgentxLogin(accountId); } catch { /* ignore */ }
    }
    void loadAccounts();
  }, [loadAccounts, login, stopPolling]);

  const handleAddQr = async () => {
    setError(""); setMsg(""); setBusy("add");
    try {
      if (login) await resetLogin();
      const snap = await addLarkAgentxQr(region);
      setLogin(snap);
      if (snap.account_id) startPolling(snap.account_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "发起扫码登录失败");
    } finally { setBusy(""); }
  };

  const handleAction = async (account: LarkAgentxAccount, action: "start" | "stop" | "restart") => {
    setError(""); setMsg(""); setBusy(`${account.id}:${action}`);
    try {
      await larkAgentxAccountAction(account.id, action);
      setMsg(action === "start" ? "已启动监听" : action === "stop" ? "已停止监听" : "已重启监听");
      await loadAccounts();
    } catch (e) {
      setError(e instanceof Error ? e.message : "账号操作失败");
    } finally { setBusy(""); }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setError(""); setBusy(`delete:${deleteTarget.id}`);
    try {
      await deleteLarkAgentxAccount(deleteTarget.id);
      setDeleteTarget(null);
      setMsg("账号已删除");
      await loadAccounts();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除账号失败");
    } finally { setBusy(""); }
  };

  const loadMemory = useCallback(async (accountId: string) => {
    try {
      setMemory(await fetchLarkAgentxMemory(accountId));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "记忆加载失败");
    }
  }, []);

  const openMemory = async (account: LarkAgentxAccount) => {
    setMemoryAccount(account); setMemory(null); setMemoryText(""); setEditing(null);
    await loadMemory(account.id);
  };

  const handleAddMemory = async () => {
    if (!memoryAccount || !memoryText.trim()) return;
    setError("");
    try {
      setMemory(await addLarkAgentxMemory(memoryAccount.id, memoryText.trim()));
      setMemoryText("");
    } catch (e) { setError(e instanceof Error ? e.message : "添加记忆失败"); }
  };

  const handleSaveMemoryEdit = async () => {
    if (!memoryAccount || !editing || !editing.text.trim()) return;
    setError("");
    try {
      setMemory(await updateLarkAgentxMemory(memoryAccount.id, editing.index, editing.text.trim()));
      setEditing(null);
    } catch (e) { setError(e instanceof Error ? e.message : "更新记忆失败"); }
  };

  const handleDeleteMemory = async (index: number) => {
    if (!memoryAccount) return;
    setError("");
    try { setMemory(await deleteLarkAgentxMemory(memoryAccount.id, index)); }
    catch (e) { setError(e instanceof Error ? e.message : "删除记忆失败"); }
  };

  if (status.runtime !== "running") {
    return (
      <Card>
        <CardHeader><CardTitle className="text-base">账号与扫码登录</CardTitle><CardDescription>服务运行后可管理账号</CardDescription></CardHeader>
        <CardContent><p className="text-sm text-muted-foreground">LarkAgentX 服务尚未运行（状态：{status.runtime}）。请先在上方重启服务。</p></CardContent>
      </Card>
    );
  }

  return (
    <>
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <div>
              <CardTitle className="text-base">账号与扫码登录</CardTitle>
              <CardDescription>使用个人飞书/Lark 网页会话登录；不暴露 cookie 和凭证。登录成功后会自动启动监听，首次启动自动补收最近 24 小时历史消息（仅入库，不自动回复）。</CardDescription>
            </div>
            <Button size="sm" variant="outline" onClick={() => void loadAccounts()}><RefreshCw className="h-3.5 w-3.5" />刷新</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {error && <div className="flex gap-2 rounded-md border border-red-300 bg-red-50 p-3 text-xs text-red-700 dark:border-red-700 dark:bg-red-900/20 dark:text-red-300"><AlertTriangle className="h-4 w-4 shrink-0" />{error}</div>}
          {msg && <div className="flex gap-2 rounded-md border border-emerald-300 bg-emerald-50 p-3 text-xs text-emerald-700 dark:border-emerald-700 dark:bg-emerald-900/20 dark:text-emerald-300"><CheckCircle2 className="h-4 w-4 shrink-0" />{msg}</div>}
          <div className="flex flex-wrap items-end gap-2">
            <div className="grid gap-1">
              <label className="text-xs text-muted-foreground">平台</label>
              <SettingSelect ariaLabel="平台" value={region} onChange={setRegion} options={REGION_OPTIONS} />
            </div>
            <Button onClick={handleAddQr} disabled={busy === "add" || !!login}>
              {busy === "add" ? <Loader2 className="h-4 w-4 animate-spin" /> : <QrCode className="h-4 w-4" />}扫码添加账号
            </Button>
          </div>
          {login && (
            <div className="rounded-md border p-3 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="text-sm font-medium">扫码登录 · {login.state || "starting"} {login.attempt ? `(第 ${login.attempt} 次)` : ""}</div>
                <Button size="sm" variant="ghost" onClick={() => void resetLogin()}>取消</Button>
              </div>
              {login.qr ? (
                <img src={login.qr} alt="登录二维码" className="h-48 w-48 rounded border bg-white object-contain" />
              ) : (
                <div className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />正在获取二维码…</div>
              )}
              {login.message && <p className="text-xs text-muted-foreground">{login.message}</p>}
              <p className="text-xs text-muted-foreground">请用飞书/Lark App 扫码并确认；取消会清理待定账号。</p>
            </div>
          )}
          <div className="space-y-2">
            {accounts.length === 0 && <p className="text-sm text-muted-foreground">还没有账号。点击「扫码添加账号」开始。</p>}
            {accounts.map((account) => {
              const running = ["starting", "connecting", "running", "reconnecting"].includes(account.state || "");
              return (
                <div key={account.id} className="rounded-md border p-3 flex flex-col gap-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-medium text-sm truncate">{account.name || account.remark || account.id}</span>
                        <Badge variant="outline">{account.region_label || account.region || "feishu"}</Badge>
                        <Badge variant={account.state === "running" ? "default" : "secondary"}>{account.state || "unknown"}</Badge>
                        {!account.has_credentials && <Badge variant="outline">未登录</Badge>}
                      </div>
                      <div className="text-xs text-muted-foreground mt-1">
                        ID: {account.id} · 后端：{account.backend === "none" ? "仅入库（不回复）" : "Ethan（受限桥接）"}
                        {account.queue && (account.queue.busy || account.queue.queued) ? ` · 处理中 ${account.queue.busy || 0} / 排队 ${account.queue.queued || 0}` : ""}
                      </div>
                      {account.error && <p className="text-xs text-red-600 mt-1 break-words">{account.error}</p>}
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      {!running ? (
                        <Button size="sm" variant="outline" disabled={busy !== "" || !account.has_credentials} onClick={() => void handleAction(account, "start")}><Play className="h-3.5 w-3.5" />启动</Button>
                      ) : (
                        <Button size="sm" variant="outline" disabled={busy !== ""} onClick={() => void handleAction(account, "stop")}><Square className="h-3.5 w-3.5" />停止</Button>
                      )}
                      <Button size="sm" variant="outline" disabled={busy !== ""} onClick={() => void handleAction(account, "restart")}><RotateCw className="h-3.5 w-3.5" />重启</Button>
                      <Button size="sm" variant="outline" onClick={() => void openMemory(account)}><Brain className="h-3.5 w-3.5" />记忆</Button>
                      <Button size="sm" variant="ghost" className="text-red-500" onClick={() => setDeleteTarget(account)}><Trash2 className="h-3.5 w-3.5" /></Button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </CardContent>
      </Card>

      <Dialog open={!!deleteTarget} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>删除账号</DialogTitle>
            <DialogDescription>删除「{deleteTarget?.name || deleteTarget?.id}」会停止监听并删除本地账号数据（含消息库），不可恢复。</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setDeleteTarget(null)}>取消</Button>
            <Button variant="destructive" disabled={!!busy} onClick={() => void confirmDelete()}>删除</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!memoryAccount} onOpenChange={(open) => !open && setMemoryAccount(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>长期记忆 · {memoryAccount?.name || memoryAccount?.id}</DialogTitle>
            <DialogDescription>每日自动记忆回顾已禁用（上游依赖 lark CLI）。以下条目仅可手动增删改，会自动附在外部消息上下文里。</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            {memory && <div className="text-xs text-muted-foreground">已用 {memory.used}/{memory.limit} 字</div>}
            <div className="max-h-64 overflow-y-auto space-y-2">
              {(memory?.entries || []).map((entry, i) => (
                <div key={`${i}-${entry}`} className="rounded border p-2 text-sm flex items-start gap-2">
                  {editing?.index === i + 1 ? (
                    <>
                      <Input value={editing.text} onChange={(e) => setEditing({ ...editing, text: e.target.value })} />
                      <Button size="sm" onClick={() => void handleSaveMemoryEdit()}>保存</Button>
                      <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>取消</Button>
                    </>
                  ) : (
                    <>
                      <span className="flex-1 break-words">{entry}</span>
                      <Button size="sm" variant="ghost" onClick={() => setEditing({ index: i + 1, text: entry })}>编辑</Button>
                      <Button size="sm" variant="ghost" className="text-red-500" onClick={() => void handleDeleteMemory(i + 1)}>删除</Button>
                    </>
                  )}
                </div>
              ))}
              {memory && memory.entries.length === 0 && <p className="text-sm text-muted-foreground">暂无条目</p>}
            </div>
            <div className="flex gap-2">
              <Input value={memoryText} maxLength={2000} placeholder="一句话记住…" onChange={(e) => setMemoryText(e.target.value)} />
              <Button disabled={!memoryText.trim()} onClick={() => void handleAddMemory()}>添加</Button>
            </div>
          </div>
          <DialogFooter><Button variant="ghost" onClick={() => setMemoryAccount(null)}>关闭</Button></DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

export function LarkAgentxTab({ onEnabledChange, onGoPlugins }: { onEnabledChange?: (enabled: boolean) => void; onGoPlugins?: () => void }) {
  const [status, setStatus] = useState<LarkAgentxStatus | null>(null);
  const [form, setForm] = useState<LarkAgentxSettings>(DEFAULT_SETTINGS);
  const [texts, setTexts] = useState({ include_chats: "", exclude_chats: "", include_senders: "", exclude_senders: "", keywords: "" });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [installLogs, setInstallLogs] = useState<string[]>([]);

  useEffect(() => {
    if (!busy || typeof fetchLarkAgentxInstallStatus !== "function") return;
    let cancelled = false;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const snapshot = await fetchLarkAgentxInstallStatus();
        if (cancelled) return;
        if (Array.isArray(snapshot?.logs)) setInstallLogs(snapshot.logs);
      } catch {
        // 后端旧版 / 尚未开始：忽略，继续等待接口返回
      }
      if (!cancelled) timer = window.setTimeout(tick, 800);
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [busy]);

  const refresh = useCallback(async () => {
    try {
      const s = await fetchLarkAgentxStatus();
      setStatus(s);
      onEnabledChange?.(!!s.enabled);
      if (s.enabled && s.can_manage) {
        const cfg = await fetchLarkAgentxSettings();
        setForm(cfg);
        setTexts({
          include_chats: cfg.include_chats.join("\n"),
          exclude_chats: cfg.exclude_chats.join("\n"),
          include_senders: cfg.include_senders.join("\n"),
          exclude_senders: cfg.exclude_senders.join("\n"),
          keywords: cfg.keywords.join("\n"),
        });
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载 LarkAgentX 状态失败");
    } finally { setLoading(false); }
  }, [onEnabledChange]);

  useEffect(() => { void refresh(); }, [refresh]);

  const set = <K extends keyof LarkAgentxSettings>(key: K, value: LarkAgentxSettings[K]) => setForm((f) => ({ ...f, [key]: value }));

  const handleSave = async () => {
    setSaving(true); setError(""); setMsg("");
    try {
      const payload: LarkAgentxSettings = {
        ...form,
        include_chats: parseList(texts.include_chats),
        exclude_chats: parseList(texts.exclude_chats),
        include_senders: parseList(texts.include_senders),
        exclude_senders: parseList(texts.exclude_senders),
        keywords: parseList(texts.keywords),
      };
      await updateLarkAgentxSettings(payload);
      setMsg("设置已保存并推送到现有账号");
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存设置失败");
    } finally { setSaving(false); }
  };

  const handleToggle = async () => {
    if (!status) return;
    setBusy("toggle"); setError(""); setMsg(""); setInstallLogs([]);
    try {
      if (status.enabled) {
        const s = await disableLarkAgentx();
        setStatus(s);
        onEnabledChange?.(false);
        setMsg("已停用 LarkAgentX，当前 profile 的托管 Skill 已清理");
      } else {
        const s = status.installed ? await enableLarkAgentx() : await (async () => {
          await installAndEnable();
          return fetchLarkAgentxStatus();
        })();
        setStatus(s);
        onEnabledChange?.(!!s.enabled);
        if (s.enabled) setMsg("LarkAgentX 已启用");
      }
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "切换启用状态失败");
      await refresh();
    } finally { setBusy(""); }
  };

  const installAndEnable = async () => {
    await installLarkAgentx();
    await enableLarkAgentx();
  };

  const handleRestart = async () => {
    setBusy("restart"); setError(""); setMsg(""); setInstallLogs([]);
    try {
      setStatus(await restartLarkAgentxRuntime());
      await refresh();
      setMsg("服务已重启");
    } catch (e) {
      setError(e instanceof Error ? e.message : "重启服务失败");
      await refresh();
    } finally { setBusy(""); }
  };

  if (loading) return <div className="p-4 text-sm text-muted-foreground">加载 LarkAgentX…</div>;
  if (!status) return <div className="p-4 text-sm text-red-600">{error || "无法加载 LarkAgentX 状态"}</div>;

  if (!status.enabled) {
    return (
      <div className="space-y-4">
        <Card>
          <CardHeader><CardTitle className="text-base">LarkAgentX 插件未启用</CardTitle><CardDescription>启用后会出现本设置页，并仅向当前 profile 的 skills 目录投放 larkagentx Skill。</CardDescription></CardHeader>
          <CardContent className="space-y-3">
            {error && <p className="text-xs text-red-600">{error}</p>}
            {busy === "toggle" && (
              <PluginInstallStatus
                hint={status.installed ? "正在启用 LarkAgentX（启动服务、推送设置并投放 Skill）" : "将安装 LarkAgentX（创建私有环境、安装依赖并启动服务）"}
                logs={installLogs}
              />
            )}
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => void handleToggle()} disabled={busy !== ""}>{busy === "toggle" ? <Loader2 className="h-4 w-4 animate-spin" /> : null}安装并启用</Button>
              {onGoPlugins && <Button variant="outline" onClick={onGoPlugins}>返回插件页</Button>}
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  const canManage = status.can_manage !== false;
  const runtimeBadge = status.runtime === "running" ? "运行中" : status.runtime === "unhealthy" ? "异常" : status.runtime === "stopped" ? "已停止" : status.runtime === "not_installed" ? "未安装" : status.runtime;

  return (
    <div className="space-y-5">
      <div>
        <h3 className="text-lg font-medium">LarkAgentX</h3>
        <p className="text-xs text-muted-foreground mt-1">通过个人飞书/Lark 网页会话收发消息，并把收到的消息交给受限的 Ethan 代理回复。非官方协议，存在账号风控/限制风险；请自行评估。</p>
      </div>
      {error && <div className="flex gap-2 rounded-md border border-red-300 bg-red-50 p-3 text-xs text-red-700 dark:border-red-700 dark:bg-red-900/20 dark:text-red-300"><AlertTriangle className="h-4 w-4 shrink-0" />{error}</div>}
      {msg && <div className="flex gap-2 rounded-md border border-emerald-300 bg-emerald-50 p-3 text-xs text-emerald-700 dark:border-emerald-700 dark:bg-emerald-900/20 dark:text-emerald-300"><CheckCircle2 className="h-4 w-4 shrink-0" />{msg}</div>}

      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <CardTitle className="text-base">服务状态</CardTitle>
              <Badge variant={status.healthy ? "default" : "secondary"}>{runtimeBadge}</Badge>
              <Badge variant="outline">{status.installed ? "已安装" : "未安装"}</Badge>
              <Badge variant="outline">v{status.version}</Badge>
            </div>
            <div className="flex flex-wrap gap-2">
              {canManage && (
                <Button size="sm" variant="outline" disabled={busy !== "" || !status.installed} onClick={() => void handleRestart()}><RefreshCw className="h-3.5 w-3.5" />重启服务</Button>
              )}
              <Button size="sm" variant={status.enabled ? "outline" : "default"} disabled={busy !== "" || !canManage} onClick={() => void handleToggle()}>
                {busy === "toggle" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}{status.enabled ? "停用插件" : "启用插件"}
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-2 text-xs text-muted-foreground">
          {status.error && <p className="text-amber-700 dark:text-amber-300">{status.error}</p>}
          <p>上游固定版本：{status.pin.slice(0, 12)}；当前 profile Skill：{status.skill?.deployed ? (status.skill.modified ? "已部署（用户已修改，停用时保留）" : "已部署") : "未部署"}。</p>
          <p>Ethan 后端只提供只读工具（get_weather、lunar_calendar、web_search）；Claude Code / Codex CLI 已禁用；外部消息无法执行 shell、读写文件或访问私有资料。</p>
          <p>自动记忆整理已禁用；手动记忆见下方账号卡片。上游代码无根目录 LICENSE，仅学习研究使用。</p>
          {busy !== "" && <PluginInstallStatus logs={installLogs} />}
        </CardContent>
      </Card>

      {!canManage && <p className="text-sm text-amber-700">该插件由其他 profile 启用，当前 profile 仅可查看状态。</p>}

      {canManage && (
        <Card>
          <CardHeader><CardTitle className="text-base">Ethan 插件设置</CardTitle><CardDescription>保存后推送到所有现有账号；remark/autostart 保留各账号原值。字段与上游设置一致（backend 固定为受限 Ethan 或仅入库）。</CardDescription></CardHeader>
          <CardContent className="space-y-4">
            <div className="grid sm:grid-cols-2 gap-3">
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">默认平台（首次扫码）</label>
                <SettingSelect ariaLabel="默认平台" value={form.region} onChange={(v) => set("region", v)} options={REGION_OPTIONS} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">本地内部端口（仅 127.0.0.1，被占用时自动改用空闲端口）</label>
                <Input type="number" min={1024} max={65535} value={form.web_port} onChange={(e) => set("web_port", Number(e.target.value) || 8765)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">Agent 后端</label>
                <SettingSelect ariaLabel="Agent 后端" value={form.backend} onChange={(v) => set("backend", v)} options={BACKEND_OPTIONS} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">模型（仅 Ethan 后端，留空跟随默认模型）</label>
                <Input value={form.model} maxLength={100} placeholder="留空使用当前默认模型" onChange={(e) => set("model", e.target.value)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">工作目录（留空；仅作上游校验/元数据，Ethan 桥接不执行 CLI）</label>
                <Input value={form.workdir} maxLength={500} placeholder="/path/to/dir" onChange={(e) => set("workdir", e.target.value)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">超时秒数（0 不限）</label>
                <Input type="number" min={0} max={86400} value={form.timeout_seconds} onChange={(e) => set("timeout_seconds", Number(e.target.value) || 0)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">上下文范围</label>
                <SettingSelect ariaLabel="上下文范围" value={form.context_scope} onChange={(v) => set("context_scope", v)} options={CONTEXT_SCOPE_OPTIONS} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">主会话回复方式</label>
                <SettingSelect ariaLabel="主会话回复方式" value={form.reply_mode} onChange={(v) => set("reply_mode", v)} options={REPLY_MODE_OPTIONS} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">回复签名（追加到末尾）</label>
                <Input value={form.reply_signature} maxLength={100} onChange={(e) => set("reply_signature", e.target.value)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">名单外拒绝回复</label>
                <Input value={form.deny_reply} maxLength={500} onChange={(e) => set("deny_reply", e.target.value)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">记忆回顾时间（HH:MM；自动回顾已禁用，仅保留字段）</label>
                <Input value={form.memory_review_at} maxLength={5} placeholder="00:00 或留空" onChange={(e) => set("memory_review_at", e.target.value)} /></div>
              <div className="grid gap-1"><label className="text-xs text-muted-foreground">触发前缀（prefix）</label>
                <Input value={form.trigger_prefix} maxLength={64} onChange={(e) => set("trigger_prefix", e.target.value)} /></div>
            </div>
            <div className="grid gap-1"><label className="text-xs text-muted-foreground">自定义系统提示词（可选，仍受不可信外部消息安全边界约束）</label>
              <Textarea rows={4} value={form.system_prompt} maxLength={8000} onChange={(e) => set("system_prompt", e.target.value)} /></div>
            <div className="grid sm:grid-cols-2 gap-3">
              <div className="space-y-2">
                <ToggleRow label="标记消息已读" checked={form.mark_read} onChange={(v) => set("mark_read", v)} />
                <ToggleRow label="话题消息回到话题" hint="关闭后发到主会话" checked={form.reply_in_topic} onChange={(v) => set("reply_in_topic", v)} />
                <ToggleRow label="收到消息先点 👌" checked={form.ack_reaction} onChange={(v) => set("ack_reaction", v)} />
                <ToggleRow label="启用长期记忆" hint="自动回顾已禁用；仍会附上以下手动记忆" checked={form.memory_enabled} onChange={(v) => set("memory_enabled", v)} />
              </div>
              <div className="space-y-2">
                <ToggleRow label="群聊仅 @ 时触发" checked={form.group_at_only} onChange={(v) => set("group_at_only", v)} />
                <ToggleRow label="处理私聊消息" checked={form.dm_enabled} onChange={(v) => set("dm_enabled", v)} />
                <ToggleRow label="处理和自己的会话" checked={form.self_chat_enabled} onChange={(v) => set("self_chat_enabled", v)} />
              </div>
            </div>
            <div className="grid gap-1">
              <label className="text-xs text-muted-foreground">处理的会话类型</label>
              <div className="flex flex-wrap gap-4 text-sm">
                {[["p2p", "私聊"], ["group", "群聊"], ["topic_group", "话题群"]].map(([id, label]) => (
                  <label key={id} className="flex items-center gap-1.5 cursor-pointer">
                    <Checkbox
                      checked={form.trigger_chat_types.includes(id)}
                      onCheckedChange={(checked) => {
                        const next = checked ? Array.from(new Set([...form.trigger_chat_types, id])) : form.trigger_chat_types.filter((x) => x !== id);
                        set("trigger_chat_types", next);
                      }}
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>
            {([
              ["include_chats", "只处理这些会话（每行/逗号一个 ID）"],
              ["exclude_chats", "忽略这些会话"],
              ["include_senders", "只处理这些发送者（名单外可配合拒绝回复）"],
              ["exclude_senders", "忽略这些发送者"],
              ["keywords", "关键词触发（每行一个）"],
            ] as const).map(([key, label]) => (
              <div className="grid gap-1" key={key}>
                <label className="text-xs text-muted-foreground">{label}</label>
                <Textarea rows={2} value={texts[key]} onChange={(e) => setTexts((t) => ({ ...t, [key]: e.target.value }))} />
              </div>
            ))}
            <p className="text-xs text-muted-foreground">
              以上是插件级基线。也可编辑账号目录 <code>~/.ethan/plugins/larkagentx/home/accounts/&lt;id&gt;/account.json</code> 的 <code>settings</code> 字段做账号级覆盖，约 3 秒内热生效、无需重启；改回基线值或删除字段即撤销。会话 ID 请用本地数字 id（来自会话列表），<code>oc_...</code> 不生效。详见 <code>docs/larkagentx.md</code>。
            </p>
            <div className="flex justify-end"><Button onClick={() => void handleSave()} disabled={saving}>{saving && <Loader2 className="h-4 w-4 animate-spin" />}保存并推送设置</Button></div>
          </CardContent>
        </Card>
      )}

      {canManage && <AccountsSection status={status} />}
    </div>
  );
}
