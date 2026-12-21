"use client";

import { useState, useEffect, useCallback, Fragment } from "react";
import { toast } from "@ethan/shared/components/toaster";
import { Button } from "@ethan/shared/ui/button";
import { Input } from "@ethan/shared/ui/input";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@ethan/shared/ui/card";
import { Badge } from "@ethan/shared/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@ethan/shared/ui/dialog";
import { RefreshCw, Plus, Trash2, Power, AlertTriangle, Loader2 } from "lucide-react";
import { PluginInstallStatus } from "@ethan/shared/components/plugin-install-status";
import {
  fetchPlugins, addPlugin, removePlugin, restartServer,
  fetchPluginInstallStatus,
  PluginInfo, PluginField,
} from "@/lib/api";
import { getServerUrl } from "@/lib/api-base";
import { MubuMcpCard } from "./mcp-mubu-card";
import { LarkAgentxCard } from "./larkagentx-card";

/**
 * 幕布卡片插在哪个插件**后面**。后端列表按 `_DISPLAY_ORDER` 排序，幕布那张统一卡片
 * 不在列表里（两条路互斥，见 routers/mubu.py），所以由这里按锚点插进去——
 * 后端保证 flomo 排在滴答清单之前，插在 flomo 后面就落在两者之间。
 * 列表里万一没有 flomo（正常不会发生，它在 PLUGIN_REGISTRY 里），末尾有兜底渲染。
 */
const MUBU_ANCHOR = "flomo";

export function PluginsTab({ onPluginsChanged }: { onPluginsChanged?: () => void } = {}) {
  const [plugins, setPlugins] = useState<PluginInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [restartNeeded, setRestartNeeded] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  // actionLoading 同时用于「移除」禁用按钮；只有安装/启用才需要展示安装进度与轮询日志。
  const [actionKind, setActionKind] = useState<"install" | "remove" | null>(null);
  const [configDialog, setConfigDialog] = useState<PluginInfo | null>(null);
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  // 启用成功但还差外部依赖（如 cua-driver）的告警，per-plugin 持久显示直到重启
  const [pluginWarnings, setPluginWarnings] = useState<Record<string, string>>({});
  // 启用成功、待重启生效的插件名：这些卡片上直接显示「重启并生效」按钮
  const [pendingRestart, setPendingRestart] = useState<Set<string>>(new Set());
  // 启用/安装期间轮询到的实时日志（按插件名）；后端不可用或旧版时为空。
  const [installLogs, setInstallLogs] = useState<Record<string, string[]>>({});

  useEffect(() => {
    if (!actionLoading || actionKind !== "install" || typeof fetchPluginInstallStatus !== "function") return;
    const pluginName = actionLoading;
    let cancelled = false;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const snapshot = await fetchPluginInstallStatus(pluginName);
        if (cancelled) return;
        if (Array.isArray(snapshot?.logs)) {
          setInstallLogs(prev => ({ ...prev, [pluginName]: snapshot.logs }));
        }
      } catch {
        // 后端旧版 / 插件尚未开始安装：忽略，继续等待接口返回
      }
      if (!cancelled) timer = window.setTimeout(tick, 800);
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [actionLoading, actionKind]);

  const loadPlugins = useCallback(async () => {
    try {
      const data = await fetchPlugins();
      setPlugins(data);
    } catch (e) {
      console.error("Failed to load plugins", e);
      toast.error("插件列表加载失败，请重试");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadPlugins(); }, [loadPlugins]);

  const showMessage = (type: "success" | "error", text: string) => {
    toast[type](text);
  };

  const markPending = (name: string, restartRequired: boolean, warning?: string) => {
    if (restartRequired) {
      setRestartNeeded(true);
      setPendingRestart(prev => new Set(prev).add(name));
    }
    if (warning) {
      setPluginWarnings(prev => ({ ...prev, [name]: warning }));
    } else {
      setPluginWarnings(prev => {
        const next = { ...prev };
        delete next[name];
        return next;
      });
    }
  };

  const handleAdd = async (plugin: PluginInfo) => {
    const hasConfigFields = plugin.fields.some(f => !f.boolean && f.key !== "enabled");
    if (hasConfigFields) {
      const defaults: Record<string, string> = {};
      plugin.fields.forEach(f => {
        defaults[f.key] = plugin.current_values[f.key] || f.default || "";
      });
      setFieldValues(defaults);
      setConfigDialog(plugin);
      return;
    }
    setActionLoading(plugin.name);
    setActionKind("install");
    setInstallLogs(prev => ({ ...prev, [plugin.name]: [] }));
    try {
      const res = await addPlugin(plugin.name);
      if (res.ok) {
        showMessage("success", res.message);
        markPending(plugin.name, res.restart_required, res.warning);
        await loadPlugins();
      } else {
        showMessage("error", res.message);
      }
    } catch {
      showMessage("error", "操作失败");
    } finally {
      setActionLoading(null);
      setActionKind(null);
    }
  };

  const handleConfigSubmit = async () => {
    if (!configDialog) return;
    setActionLoading(configDialog.name);
    setActionKind("install");
    const pluginName = configDialog.name;
    setConfigDialog(null);
    setInstallLogs(prev => ({ ...prev, [pluginName]: [] }));
    try {
      const res = await addPlugin(pluginName, fieldValues);
      if (res.ok) {
        showMessage("success", res.message);
        markPending(pluginName, res.restart_required, res.warning);
        await loadPlugins();
      } else {
        showMessage("error", res.message);
      }
    } catch {
      showMessage("error", "操作失败");
    } finally {
      setActionLoading(null);
      setActionKind(null);
    }
  };

  const handleRemove = async (plugin: PluginInfo) => {
    setActionLoading(plugin.name);
    setActionKind("remove");
    try {
      const res = await removePlugin(plugin.name);
      if (res.ok) {
        showMessage("success", res.message);
        if (res.restart_required) setRestartNeeded(true);
        setPendingRestart(prev => {
          const next = new Set(prev);
          next.delete(plugin.name);
          return next;
        });
        await loadPlugins();
      } else {
        showMessage("error", res.message);
      }
    } catch {
      showMessage("error", "操作失败");
    } finally {
      setActionLoading(null);
      setActionKind(null);
    }
  };

  const handleRestart = async () => {
    setRestarting(true);
    try {
      await restartServer();
    } catch {
      // expected - server will disconnect
    }
    // Poll health until server is back
    const poll = async () => {
      for (let i = 0; i < 30; i++) {
        await new Promise(r => setTimeout(r, 2000));
        try {
          const res = await fetch(`${getServerUrl()}/api/health`);
          if (res.ok) {
            setRestarting(false);
            setRestartNeeded(false);
            setPendingRestart(new Set());
            setPluginWarnings({});
            showMessage("success", "服务已重启");
            await loadPlugins();
            return;
          }
        } catch {
          // still restarting
        }
      }
      setRestarting(false);
      showMessage("error", "重启超时，请手动检查服务状态");
    };
    poll();
  };

  const statusBadge = (status: string, pluginName?: string) => {
    switch (status) {
      case "enabled":
        return <Badge variant="default" className="bg-green-600">已启用</Badge>;
      case "disabled":
        return <Badge variant="secondary">{pluginName === "lark-channel" ? "已停用" : "未配置"}</Badge>;
      case "not_installed":
        return <Badge variant="secondary">未安装</Badge>;
      case "always":
        return <Badge variant="outline">始终可用</Badge>;
      default:
        return <Badge variant="secondary">{status}</Badge>;
    }
  };

  if (loading) {
    return <div className="text-sm text-muted-foreground">加载中...</div>;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="text-lg font-medium">插件管理</h3>
        <Button variant="ghost" size="sm" onClick={loadPlugins}>
          <RefreshCw className="h-4 w-4" />
        </Button>
      </div>

      {restartNeeded && (
        <div className="sticky top-0 z-10 flex items-center justify-between gap-3 rounded-md border border-orange-400 bg-orange-50 dark:border-orange-500 dark:bg-orange-900/30 px-4 py-3 shadow-md">
          <span className="text-sm font-medium text-orange-900 dark:text-orange-100">
            配置已更新，重启后才会生效
          </span>
          <Button size="sm" variant="default" onClick={handleRestart} disabled={restarting}>
            <Power className="h-3 w-3 mr-1" />
            {restarting ? "重启中..." : "重启并生效"}
          </Button>
        </div>
      )}



      <div className="grid gap-3">
        {plugins.map(plugin => {
          const warning = pluginWarnings[plugin.name];
          const needsRestart = pendingRestart.has(plugin.name);
          return (
            <Fragment key={plugin.name}>
              <Card>
              <CardHeader>
                <div className="flex items-center justify-between">
                  <div className="space-y-1">
                    <CardTitle className="text-base flex items-center gap-2">
                      {plugin.label || plugin.name}
                      {statusBadge(plugin.status, plugin.name)}
                    </CardTitle>
                    <CardDescription>{plugin.description}</CardDescription>
                  </div>
                  <div>
                    {plugin.category !== "builtin" && (
                      needsRestart ? (
                        <Button
                          variant="default"
                          size="sm"
                          onClick={handleRestart}
                          disabled={restarting}
                        >
                          <Power className="h-4 w-4 mr-1" />
                          {restarting ? "重启中..." : "重启并生效"}
                        </Button>
                      ) : plugin.status === "enabled" ? (
                        plugin.name === "lark-channel" ? (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => handleRemove(plugin)}
                            disabled={actionLoading === plugin.name}
                          >
                            <Power className="h-4 w-4 mr-1" />
                            {actionLoading === plugin.name ? "停用中…" : "停用"}
                          </Button>
                        ) : (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => handleRemove(plugin)}
                            disabled={actionLoading === plugin.name}
                          >
                            <Trash2 className="h-4 w-4 mr-1" />
                            移除
                          </Button>
                        )
                      ) : plugin.status !== "always" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => handleAdd(plugin)}
                          disabled={actionLoading === plugin.name}
                        >
                          {actionLoading === plugin.name ? (
                            <Loader2 className="h-4 w-4 mr-1 animate-spin" />
                          ) : (
                            <Plus className="h-4 w-4 mr-1" />
                          )}
                          {actionLoading === plugin.name
                            ? (plugin.name === "lark-channel" ? "启用中…" : "安装中…")
                            : "启用"}
                        </Button>
                      ) : null
                    )}
                  </div>
                </div>
              </CardHeader>
              {actionLoading === plugin.name && actionKind === "install" && (
                <CardContent className="pt-0 pb-0">
                  <PluginInstallStatus
                    hint={plugin.name === "lark-channel" ? "正在恢复与飞书的长连接…" : plugin.install_hint}
                    logs={installLogs[plugin.name]}
                  />
                </CardContent>
              )}
              {warning && (
                <CardContent className="pt-0 pb-0">
                  <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 dark:border-amber-600 dark:bg-amber-900/20 p-3">
                    <AlertTriangle className="h-4 w-4 mt-0.5 text-amber-600 dark:text-amber-400 flex-shrink-0" />
                    <p className="text-xs text-amber-900 dark:text-amber-200 whitespace-pre-line">{warning}</p>
                  </div>
                </CardContent>
              )}
            </Card>
              {plugin.name === MUBU_ANCHOR && <MubuMcpCard />}
            {plugin.name === MUBU_ANCHOR && <LarkAgentxCard onChanged={onPluginsChanged} />}
            </Fragment>
          );
        })}
        {/* 兜底：列表里没找到锚点时仍要渲染，否则幕布卡片会凭空消失 */}
        {!plugins.some(p => p.name === MUBU_ANCHOR) && <MubuMcpCard />}
        {!plugins.some(p => p.name === MUBU_ANCHOR) && <LarkAgentxCard onChanged={onPluginsChanged} />}
      </div>

      {/* Config dialog for plugins with fields */}
      <Dialog open={!!configDialog} onOpenChange={(open) => !open && setConfigDialog(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>配置插件: {configDialog?.label || configDialog?.name}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-4">
            {configDialog?.fields
              .filter(f => !f.boolean)
              .map(field => (
                <div key={field.key} className="space-y-2">
                  <label className="text-sm font-medium">{field.label}</label>
                  <Input
                    type={field.secret ? "password" : "text"}
                    placeholder={field.hint || field.default}
                    value={fieldValues[field.key] || ""}
                    onChange={(e) => setFieldValues(v => ({ ...v, [field.key]: e.target.value }))}
                  />
                  {field.hint && (
                    <p className="text-xs text-muted-foreground">{field.hint}</p>
                  )}
                </div>
              ))}
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfigDialog(null)}>取消</Button>
            <Button onClick={handleConfigSubmit}>确认</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
