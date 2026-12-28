import { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { Pencil, Check, X, RefreshCw, Link2, RotateCw, Pin, PinOff, Copy } from "lucide-react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Clock, Calendar } from "lucide-react";
import { Button } from "@ethan/shared/ui/button";
import { isScheduledSession, scheduledSessionTitle, renameSession, regenSessionTitle, fetchSchedules, updateSchedule, updateSchedulePrompt, patchSchedule, triggerSchedule, type ScheduleJob } from "@/lib/api";
import { getApiUrl } from "@/lib/api-base";
import { HeaderFillet } from "@/components/header-fillet";
import { fmtTokens } from "@/lib/utils";
import { formatTrigger, formatNextRun } from "@/lib/utils";
import { ThemePicker } from "./theme-picker";
import type { Usage } from "@ethan/shared/chat/types";
import { ScheduleJobDialog, type ScheduleJobLike, type ScheduleJobPatch } from "@ethan/shared/components/schedule-job-dialog";
import { findScheduleJob, scheduleJobLink } from "@ethan/shared/lib/schedule-session";
import { toast } from "@ethan/shared/components/toaster";
import { ServerStatusBadge } from "@/components/server-status-badge";
import { Input } from "@ethan/shared/ui/input";

interface ChatHeaderProps {
  sessionId: string | null;
  title: string;
  source: string;
  isScheduled?: boolean;
  usage: Usage;
  schedules: ScheduleJob[];
  pinnedAt?: number;
  /**
   * 外部内核自己的 session id（DSH 的 `session-xxx` / Claude 的 UUID）。
   *
   * 用户需要它去命令行定位具体对话（如 `dsh --session-id <id>`），所以展示在标题下方
   * 并带复制按钮。原生内核下为空——那时用 Ethan 自己的会话 id，不需要额外展示。
   */
  kernelSessionId?: string;
  /** 产生这个 id 的内核名（dsh / claude_code / pi …），用于标注来源 */
  kernelKind?: string;
  onTitleChange: (title: string) => void;
  onTogglePin?: () => void;
  /** 刷新后的定时任务列表回写父组件，保证顶部 banner 与列表一致。 */
  onSchedulesChange?: (schedules: ScheduleJob[]) => void;
  onReloadChat?: () => void;
}

const SOURCE_LABEL: Record<string, string> = { lark: "飞书", repl: "命令行", web: "Web", desktop: "桌面端", heartbeat: "心跳" };
const SOURCE_COLOR: Record<string, string> = {
  lark: "bg-blue-500/15 text-blue-600 dark:text-blue-400",
  repl: "bg-purple-500/15 text-purple-600 dark:text-purple-400",
  web: "bg-green-500/15 text-green-600 dark:text-green-400",
  desktop: "bg-cyan-500/15 text-cyan-600 dark:text-cyan-400",
  heartbeat: "bg-orange-500/15 text-orange-600 dark:text-orange-400",
};

export function ChatHeader({ sessionId, title, source, isScheduled, usage, schedules, pinnedAt, kernelSessionId, kernelKind, onTitleChange, onTogglePin, onReloadChat, onSchedulesChange }: ChatHeaderProps) {
  const [isEditing, setIsEditing] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [editingTitle, setEditingTitle] = useState("");
  const [copied, setCopied] = useState(false);
  const [detailJobId, setDetailJobId] = useState("");
  const [detailOpen, setDetailOpen] = useState(false);
  const [triggeringId, setTriggeringId] = useState("");
  // 本地副本：保存/暂停/触发后立即刷新顶部 banner 与弹窗，不依赖父组件重渲染。
  const [localSchedules, setLocalSchedules] = useState<ScheduleJob[]>(schedules);
  useEffect(() => { setLocalSchedules(schedules); }, [schedules]);
  // 内核 session id 的复制反馈，与上面「复制会话链接」的 copied 分开
  const [kernelCopied, setKernelCopied] = useState(false);
  const hasUsage = usage.input > 0 || usage.output > 0;

  // 窗口拖拽：整个 header 区域可拖拽移动窗口（用 Tauri JS API，不依赖 data-tauri-drag-region）
  // 注意：必须排除交互元素，否则 startDragging() 会抢占 mousedown 导致按钮 click 永不触发
  const headerRef = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = headerRef.current;
    if (!el) return;
    const onMouseDown = (e: MouseEvent) => {
      // 点击在交互元素上时不发起拖拽，让按钮/输入框正常响应
      const target = e.target as HTMLElement;
      if (target.closest('button, a, input, select, textarea, [role="button"], [data-slot="button"]')) return;
      if (e.buttons === 1) {
        // 双击最大化，单击拖拽
        e.detail === 2
          ? getCurrentWindow().toggleMaximize()
          : getCurrentWindow().startDragging();
      }
    };
    el.addEventListener("mousedown", onMouseDown);
    return () => el.removeEventListener("mousedown", onMouseDown);
  }, []);

  const navigate = useNavigate();
  const go = (path: string) => navigate(path);

  const refreshSchedules = async () => {
    try {
      const next = await fetchSchedules();
      setLocalSchedules(next);
      onSchedulesChange?.(next);
    } catch (e) {
      console.error("Failed to refresh schedules", e);
    }
  };

  const handleUpdate = async (id: string, patch: ScheduleJobPatch) => {
    try {
      await updateSchedule(id, patch);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "修改定时任务失败");
      throw e;
    }
    await refreshSchedules();
  };

  const handleUpdatePrompt = async (id: string, prompt: string) => {
    try {
      await updateSchedulePrompt(id, prompt);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "修改任务内容失败");
      throw e;
    }
    await refreshSchedules();
  };

  const handleToggleStatus = async (job: ScheduleJobLike) => {
    try {
      await patchSchedule(job.id, job.status === "active" ? "paused" : "active");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "切换任务状态失败");
    }
    await refreshSchedules();
  };

  const handleTrigger = async (job: ScheduleJobLike) => {
    setTriggeringId(job.id);
    try {
      await triggerSchedule(job.id);
      toast.success(`已触发「${job.name}」，任务将在后台执行`);
    } catch (e) {
      toast.error(`触发「${job.name}」失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setTriggeringId("");
    }
  };

  const startEdit = () => {
    setEditingTitle(title);
    setIsEditing(true);
  };

  const commitRename = async () => {
    const trimmed = editingTitle.trim();
    if (trimmed && sessionId) {
      await renameSession(sessionId, trimmed);
      onTitleChange(trimmed);
      // 同步 Sidebar：重命名后立即广播事件，不等 3s 轮询
      window.dispatchEvent(new CustomEvent("session:title-updated", { detail: { sessionId, title: trimmed } }));
    }
    setIsEditing(false);
  };

  const cancelEdit = () => setIsEditing(false);

  const scheduled = isScheduledSession({ title, source, is_scheduled: isScheduled });
  const matchJob = scheduled ? findScheduleJob(localSchedules, sessionId, title) : undefined;
  const detailJob = detailJobId ? localSchedules.find(j => j.id === detailJobId) ?? null : null;
  const currentJob = matchJob ? localSchedules.find(j => j.id === matchJob.id) ?? matchJob : undefined;

  const scheduleBanner = scheduled ? (() => {
    if (!currentJob) {
      return (
        <div className="mt-2 text-xs bg-muted/50 rounded-md p-2 flex items-center justify-between gap-4 text-muted-foreground border border-border/50">
          <span className="flex items-center gap-1"><Clock className="h-3 w-3" /> 定时任务</span>
          <Button
            variant="link"
            size="sm"
            className="h-auto px-0 py-0 text-xs no-underline hover:no-underline hover:opacity-70"
            onClick={() => go("/schedule")}
          >查看定时任务列表</Button>
        </div>
      );
    }
    return (
      <div className="mt-2 text-xs bg-muted/50 rounded-md p-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-muted-foreground border border-border/50">
        <Button
          variant="ghost"
          className="h-auto min-w-0 flex-wrap justify-start gap-x-4 gap-y-1 rounded-md px-0 py-0 text-xs font-normal text-muted-foreground hover:bg-transparent hover:text-foreground transition-colors"
          onClick={() => { setDetailJobId(currentJob.id); setDetailOpen(true); }}
          aria-label={`查看定时任务详情：${currentJob.name}`}
          title="查看定时任务详情"
        >
          <span className="font-medium text-foreground truncate max-w-[240px]">{currentJob.name}</span>
          <span className={currentJob.status === "active" ? "text-green-600 dark:text-green-400" : ""}>
            {currentJob.status === "active" ? "运行中" : "已暂停"}
          </span>
          <span className="flex items-center gap-1"><Clock className="h-3 w-3" /> {formatTrigger(currentJob.trigger)}</span>
          <span className="flex items-center gap-1"><Calendar className="h-3 w-3" /> 下次执行: {currentJob.next_run_time ? formatNextRun(currentJob.next_run_time) : "暂无下次执行"}</span>
        </Button>
        <Button
          variant="link"
          size="sm"
          className="ml-auto h-auto shrink-0 px-0 py-0 text-xs no-underline hover:no-underline hover:opacity-70"
          onClick={() => go(scheduleJobLink(currentJob.id))}
        >在列表中查看</Button>
      </div>
    );
  })() : null;

  return (
    <>
    <header ref={headerRef} className="relative h-auto min-h-16 border-b border-border flex flex-col justify-center px-4 py-2 shrink-0 bg-sidebar cursor-grab active:cursor-grabbing">
      <HeaderFillet />
      <div className="flex items-center gap-3 w-full">
        {sessionId && title && (
          isEditing ? (
            <div className="flex items-center gap-1 flex-1 min-w-0">
              <Input
                autoFocus
                value={editingTitle}
                onChange={(e) => setEditingTitle(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") commitRename(); if (e.key === "Escape") cancelEdit(); }}
                className="h-auto flex-1 min-w-0 bg-transparent outline-none border-b border-primary text-lg font-semibold"
              />
              <Button variant="ghost" size="icon-xs" onClick={commitRename} className="size-6 rounded px-0 text-primary hover:bg-transparent hover:text-primary hover:opacity-70"><Check className="h-4 w-4" /></Button>
              <Button variant="ghost" size="icon-xs" onClick={cancelEdit} className="size-6 rounded px-0 text-muted-foreground hover:bg-transparent hover:text-muted-foreground hover:opacity-70"><X className="h-4 w-4" /></Button>
            </div>
          ) : (
            <div className="flex items-center gap-1 group min-w-0 flex-1">
              <Button
                variant="ghost"
                className="h-auto min-w-0 items-center gap-1.5 rounded px-0 py-0 text-lg font-semibold text-foreground hover:bg-transparent hover:text-primary"
                onClick={startEdit}
                title="Click to rename"
              >
                <span key={title} className="truncate animate-in fade-in slide-in-from-bottom-1 duration-300">{scheduledSessionTitle(title)}</span>
                <Pencil className="h-3 w-3 opacity-0 group-hover:opacity-50 shrink-0" />
              </Button>
              <Button
                variant="ghost"
                size="icon-xs"
                className="size-5 shrink-0 rounded px-0 text-muted-foreground opacity-0 hover:bg-transparent hover:text-primary hover:opacity-100 group-hover:opacity-50"
                onClick={async (e) => {
                  e.stopPropagation();
                  if (!sessionId) return;
                  setRegenerating(true);
                  const newTitle = await regenSessionTitle(sessionId);
                  setRegenerating(false);
                  if (newTitle) {
                    onTitleChange(newTitle);
                    // 同步 Sidebar：更新标题后立即广播事件
                    window.dispatchEvent(new CustomEvent("session:title-updated", { detail: { sessionId, title: newTitle } }));
                  } else {
                    alert("标题重新生成失败");
                  }
                }}
                title="更新标题"
              >
                <RefreshCw className={`h-3 w-3 ${regenerating ? "animate-spin" : ""}`} />
              </Button>
              {onTogglePin && (
                <Button
                  variant="ghost"
                  size="icon-xs"
                  className={`size-5 shrink-0 rounded px-0 hover:bg-transparent hover:text-primary ${pinnedAt && pinnedAt > 0 ? "opacity-70 text-primary" : "opacity-0 text-muted-foreground group-hover:opacity-50 hover:opacity-100"}`}
                  onClick={(e) => { e.stopPropagation(); onTogglePin(); }}
                  title={pinnedAt && pinnedAt > 0 ? "取消置顶" : "置顶"}
                >
                  {pinnedAt && pinnedAt > 0 ? <PinOff className="h-3 w-3" /> : <Pin className="h-3 w-3" />}
                </Button>
              )}
            </div>
          )
        )}

        {sessionId && source && (
          <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-medium shrink-0 ${SOURCE_COLOR[source] || "bg-muted text-muted-foreground"}`}>
            {SOURCE_LABEL[source] || source}
          </span>
        )}

        {/* 外部内核的 session id：用户拿它去命令行定位这条对话。
            只在用外部内核时出现（原生内核用 Ethan 自己的会话 id，无需展示）。 */}
        {kernelSessionId && (
          <span
            className="flex items-center gap-1 shrink-0 rounded-full bg-muted/60 px-2 py-0.5 text-[10px] text-muted-foreground"
            title={`${kernelKind || "外部内核"} 会话 ID —— 可在命令行用 --session-id 定位这条对话`}
          >
            <span className="opacity-60">{kernelKind || "kernel"}:</span>
            <code className="font-mono">{kernelSessionId.slice(0, 12)}{kernelSessionId.length > 12 ? "…" : ""}</code>
            <Button
              variant="ghost"
              size="icon-xs"
              className="size-4 rounded px-0 hover:bg-transparent hover:text-primary"
              onClick={async (e) => {
                e.stopPropagation();
                try {
                  await navigator.clipboard.writeText(kernelSessionId);
                  setKernelCopied(true);
                  setTimeout(() => setKernelCopied(false), 1500);
                } catch {
                  window.prompt("复制这个 session id：", kernelSessionId);
                }
              }}
              title="复制完整 session id"
            >
              {kernelCopied ? <Check className="h-2.5 w-2.5 text-green-500" /> : <Copy className="h-2.5 w-2.5" />}
            </Button>
          </span>
        )}

        {hasUsage && (
          <span className="text-xs text-muted-foreground ml-auto" title={`本次对话累计：↑${usage.input.toLocaleString()} ↓${usage.output.toLocaleString()}${usage.cache > 0 ? ` ⚡${usage.cache.toLocaleString()}` : ""}`}>
            ↑{fmtTokens(usage.input)} ↓{fmtTokens(usage.output)}{usage.cache > 0 ? ` ⚡${fmtTokens(usage.cache)}` : ""}
          </span>
        )}

        {sessionId && (
          <div className="relative">
            <Button
              variant="ghost"
              size="icon"
              className={hasUsage ? "ml-2" : "ml-auto"}
              onClick={async () => {
                try {
                  const url = `${getApiUrl().replace(/\/api\/?$/, "")}/chat/${sessionId}/`;
                  await navigator.clipboard.writeText(url);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                } catch (e) {
                  alert("复制失败: " + (e as Error).message);
                }
              }}
              title="复制 Web 地址"
            >
              <Link2 className="h-4 w-4" />
            </Button>
            {copied && (
              <div className="absolute right-0 top-full mt-1 z-50 px-2 py-1 rounded-md bg-foreground text-background text-xs whitespace-nowrap shadow-md animate-in fade-in slide-in-from-top-1 duration-150">
                已复制 ✓
              </div>
            )}
          </div>
        )}
        {onReloadChat && (
          <Button
            variant="ghost"
            size="icon"
            onClick={onReloadChat}
            title="重新加载对话"
          >
            <RotateCw className="h-4 w-4" />
          </Button>
        )}
        {/* 空会话（没有 sessionId / usage）时前面的元素都不会顶开剩余空间，
            这里必须自己用 ml-auto 靠右，否则调色盘和服务状态会贴着标题左侧显示 */}
        <ThemePicker className={hasUsage || sessionId ? "ml-2" : "ml-auto"} />
        <ServerStatusBadge
          variant="compact"
          className="ml-2"
        />
      </div>

      {scheduleBanner}
    </header>
    <ScheduleJobDialog
      open={detailOpen}
      job={detailJob}
      onOpenChange={(o) => { setDetailOpen(o); if (!o) setDetailJobId(""); }}
      onUpdate={handleUpdate}
      onUpdatePrompt={handleUpdatePrompt}
      onToggleStatus={handleToggleStatus}
      onTrigger={handleTrigger}
      triggering={!!detailJob && triggeringId === detailJob.id}
      onOpenSession={(job) => { setDetailOpen(false); setDetailJobId(""); go(`/chat/${job.session_id}`); }}
      onFindInList={(job) => { setDetailOpen(false); setDetailJobId(""); go(scheduleJobLink(job.id)); }}
    />
    </>
  );
}
