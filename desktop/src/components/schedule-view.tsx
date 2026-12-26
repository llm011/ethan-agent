import { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom"
import {
  ScheduleJob, createSchedule, fetchSchedules, deleteSchedule, patchSchedule, updateSchedulePrompt, updateSchedule, triggerSchedule,
  fetchSessions, SessionInfo, isScheduledSession, scheduledSessionTitle,
} from "@/lib/api";
import { Badge } from "@ethan/shared/ui/badge";
import { Button } from "@ethan/shared/ui/button";
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from "@ethan/shared/ui/tooltip";
import { ScrollArea } from "@ethan/shared/ui/scroll-area";
import { Card, CardContent, CardHeader, CardTitle, CardDescription, CardFooter } from "@ethan/shared/ui/card";
import { Loader2, RefreshCw, Play, Pause, Trash2, MessageSquare, ChevronDown, ChevronRight, Pencil, Clock, TerminalSquare, Zap } from "lucide-react";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { toast } from "@ethan/shared/components/toaster";
import { formatTrigger, formatNextRun } from "@/lib/utils";
import { Input } from "@ethan/shared/ui/input";
import { Checkbox } from "@ethan/shared/ui/checkbox";
import { ScheduleCostSummary } from "./schedule-cost-summary";
import { filterScheduleJobs } from "@ethan/shared/lib/schedule-filter";
import { filterPausedSchedules, filterScheduleTags, scheduleLabels, scheduleSceneLabel, scheduleTagBackground } from "@ethan/shared/lib/schedule-tags";
import { ScheduleTagChips } from "@ethan/shared/components/schedule-tags";
import { ScheduleCreateDialog } from "@ethan/shared/components/schedule-create-dialog";
import { ScheduleJobDialog, type ScheduleJobLike } from "@ethan/shared/components/schedule-job-dialog";
import { HeaderFillet } from "@/components/header-fillet";
import { handleHeaderWindowMouseDown } from "@/lib/header-window-drag";

// all 模式截断展示的时间窗：今天 + 未来 2 天；更远期的折叠进「还有 N 个…点击展开」
const ALL_VIEW_FUTURE_DAYS = 2;

// ── Timeline helpers ─────────────────────────────────────────────
interface DateGroup {
  year: number;
  month: number;
  day: number;
  key: string;        // "2026-07-14"
  jobs: ScheduleJob[];
}

function groupJobsByDate(jobs: ScheduleJob[]): DateGroup[] {
  const map = new Map<string, DateGroup>();
  const noDateJobs: ScheduleJob[] = [];

  for (const job of jobs) {
    if (!job.next_run_time) {
      noDateJobs.push(job);
      continue;
    }
    const d = new Date(job.next_run_time);
    if (isNaN(d.getTime())) {
      noDateJobs.push(job);
      continue;
    }
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (!map.has(key)) {
      map.set(key, { year: d.getFullYear(), month: d.getMonth() + 1, day: d.getDate(), key, jobs: [] });
    }
    map.get(key)!.jobs.push(job);
  }

  // Sort groups chronologically
  const sorted = Array.from(map.values()).sort((a, b) => a.key.localeCompare(b.key));
  // Append no-date jobs as a special group at the end
  if (noDateJobs.length > 0) {
    sorted.push({ year: 0, month: 0, day: 0, key: "no-date", jobs: noDateJobs });
  }
  // Sort jobs within each group by time
  for (const g of sorted) {
    g.jobs.sort((a, b) => {
      if (!a.next_run_time && !b.next_run_time) return 0;
      if (!a.next_run_time) return 1;
      if (!b.next_run_time) return -1;
      return new Date(a.next_run_time).getTime() - new Date(b.next_run_time).getTime();
    });
  }
  return sorted;
}

function getTimeStr(nextRun: string | null): string {
  if (!nextRun) return "--:--";
  const d = new Date(nextRun);
  if (isNaN(d.getTime())) return "--:--";
  return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

// today 视图的时间窗：下次执行在今明两天。tab badge 与列表共用同一个判断，
// 保证两边的数字永远一致（badge 与列表口径分叉会被当成计数错误）。
function dayKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function inTodayWindow(j: ScheduleJob): boolean {
  if (!j.next_run_time) return false; // 暂停/无下次执行的任务不属于今明窗口
  const d = new Date(j.next_run_time);
  if (isNaN(d.getTime())) return false;
  const now = new Date();
  const key = dayKey(d);
  return key === dayKey(now) || key === dayKey(new Date(now.getTime() + 86400000));
}

export function ScheduleView() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const targetJobId = searchParams.get("job") || "";
  const [jobs, setJobs] = useState<ScheduleJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");
  const searching = searchQuery.trim().length > 0;
  const [showPaused, setShowPaused] = useState(() => !!targetJobId);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const filteredJobs = useMemo(() => filterPausedSchedules(filterScheduleJobs(jobs, searchQuery), showPaused), [jobs, searchQuery, showPaused]);
  const [viewMode, setViewMode] = useState<"today" | "all">(() => (targetJobId ? "all" : "today"));
  const [viewLayout, setViewLayout] = useState<"timeline" | "list">(() => (targetJobId ? "list" : "timeline"));
  const [expandAll, setExpandAll] = useState(() => !!targetJobId); // all 模式下点「展开」后不再按时间窗截断，保证与 tab badge 数一致
  const [confirmState, setConfirmState] = useState<{ open: boolean; id: string }>({ open: false, id: "" });
  const [scheduledSessions, setScheduledSessions] = useState<SessionInfo[]>([]);
  const [sessionsExpanded, setSessionsExpanded] = useState(false);
  const [heartbeatSessions, setHeartbeatSessions] = useState<SessionInfo[]>([]);
  const [heartbeatExpanded, setHeartbeatExpanded] = useState(false);
  // 从定时会话顶部跳转过来时，用 ?job= 定位并高亮对应任务
  const [highlightJobId, setHighlightJobId] = useState(targetJobId);
  const scrolledJobRef = useRef("");
  const [detailJobId, setDetailJobId] = useState("");
  const detailJob = useMemo(() => jobs.find(j => j.id === detailJobId) ?? null, [jobs, detailJobId]);

  // ── Scene 维度：work / life 预置 + 动态发现 ──
  const scenes = useMemo(() => {
    const set = new Set<string>(["work", "life"]);
    jobs.forEach(j => set.add(j.scene || "work"));
    return Array.from(set).sort((a, b) => {
      if (a === "work") return -1;
      if (b === "work") return 1;
      if (a === "life") return -1;
      if (b === "life") return 1;
      return a.localeCompare(b);
    });
  }, [jobs]);

  const sceneLabel = scheduleSceneLabel;
  const tagOptions = useMemo(() => [
    ...scenes.map(scene => ({ key: `scene:${scene}`, label: sceneLabel(scene) })),
    ...Array.from(new Set(jobs.flatMap(job => job.tags ?? []))).sort().map(tag => ({ key: `tag:${tag}`, label: tag })),
  ], [scenes, jobs]);

  // 按 scene 过滤
  const sceneJobs = useMemo(
    () => filterScheduleTags(filteredJobs, selectedTags),
    [filteredJobs, selectedTags],
  );

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchSchedules();
      setJobs(data);
    } catch (e) {
      console.error("Failed to load schedules", e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
    fetchSessions(100, 0, undefined, undefined, undefined, false, false, undefined, undefined, undefined, "scheduled")
      .then(all => setScheduledSessions(all.filter(isScheduledSession)))
      .catch(e => console.error("Failed to load scheduled sessions", e));
    fetchSessions(100, 0, undefined, undefined, undefined, false, false, "[心跳]")
      .then(setHeartbeatSessions)
      .catch(e => console.error("Failed to load heartbeat sessions", e));
  }, [loadData]);

  const toggleStatus = async (job: ScheduleJobLike) => {
    const newState = job.status === "active" ? "paused" : "active";
    setJobs(prev => prev.map(j => j.id === job.id ? { ...j, status: newState } : j));
    try {
      await patchSchedule(job.id, newState);
      await loadData();
    } catch (e) {
      console.error("Failed to toggle schedule status", e);
      await loadData();
    }
  };

  const removeJob = (id: string) => {
    setConfirmState({ open: true, id });
  };

  const doRemoveJob = async () => {
    const id = confirmState.id;
    setConfirmState({ open: false, id: "" });
    setJobs(prev => prev.filter(j => j.id !== id));
    try {
      await deleteSchedule(id);
      await loadData();
    } catch (e) {
      console.error("Failed to delete schedule", e);
      await loadData();
    }
  };

  const openJobDetail = (job: ScheduleJob) => setDetailJobId(job.id);
  const closeJobDetail = () => setDetailJobId("");

  const updateJobFields = async (id: string, patch: { title?: string; scene?: string; tags?: string[]; cron?: string; crons?: string[] }) => {
    const original = jobs.find(j => j.id === id);
    try {
      await updateSchedule(id, patch);
      setJobs(prev => prev.map(j => j.id === id ? {
        ...j,
        ...(patch.title !== undefined ? { name: patch.title } : {}),
        ...(patch.scene !== undefined ? { scene: patch.scene } : {}),
        ...(patch.tags !== undefined ? { tags: patch.tags } : {}),
        ...(patch.cron ? { cron: patch.cron } : {}),
        ...(patch.crons ? { crons: patch.crons } : {}),
      } : j));
      // cron 变了刷新 next_run_time；scene 变了任务会离开当前分类，重新拉取让列表和 tab 对齐
      if (patch.cron || (patch.scene !== undefined && original && patch.scene !== original.scene)) await loadData();
    } catch (e) {
      console.error("Failed to update schedule", e);
      toast.error(e instanceof Error ? e.message : "修改定时任务失败");
      throw e;
    }
  };

  const updateJobPrompt = async (id: string, newPrompt: string) => {
    try {
      await updateSchedulePrompt(id, newPrompt);
      setJobs(prev => prev.map(j => j.id === id ? { ...j, prompt: newPrompt } : j));
    } catch (e) {
      console.error("Failed to update schedule prompt", e);
      toast.error(e instanceof Error ? e.message : "修改任务内容失败");
      throw e;
    }
  };

  // ?job= 定位：展开全部并切到列表，高亮几秒后恢复；数据加载完成后滚动到目标卡片
  useEffect(() => {
    if (!targetJobId) return;
    setViewMode("all");
    setViewLayout("list");
    setExpandAll(true);
    setShowPaused(true);
    setSearchQuery("");
    setSelectedTags([]);
    setHighlightJobId(targetJobId);
    const clear = setTimeout(() => setHighlightJobId(""), 4000);
    return () => clearTimeout(clear);
  }, [targetJobId]);

  useEffect(() => {
    if (!targetJobId || scrolledJobRef.current === targetJobId) return;
    if (!jobs.some(j => j.id === targetJobId)) return;
    const timer = setTimeout(() => {
      scrolledJobRef.current = targetJobId;
      document.getElementById(`schedule-job-${targetJobId}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }, 60);
    return () => clearTimeout(timer);
  }, [targetJobId, jobs]);

  const [triggeringId, setTriggeringId] = useState<string>("");
  const triggerJob = async (job: ScheduleJobLike) => {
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

  // today 模式：只展示今天+明天的任务；all 模式：过去全部 + 今天到未来 futureDays 天，点「展开」看剩余
  const visibleJobs = useMemo(() => {
    // 搜索时覆盖当前分类的所有日期，包括暂停与折叠的远期任务。
    if (searching) return sceneJobs;
    const now = new Date();
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (viewMode === "today") {
      return sceneJobs.filter(j => inTodayWindow(j) || (showPaused && j.status === "paused"));
    }
    // all 模式：展开后不再截断（badge 数的是分类全部任务，列表必须能对上，
    // 否则 tab 显示 4 个列表只有 3 个，第 4 个像凭空消失）
    if (expandAll) return sceneJobs;
    // 截断时：过去的全部 + 今天到未来 ALL_VIEW_FUTURE_DAYS 天（含当天全天）+ 无下次执行时间的任务。
    // -1ms 让「今天+N 天」严格覆盖到 23:59:59，整点 00:00 的任务（如每周一
    // 00:00 的 cron）不会被边界差一毫秒挤出去。
    const maxTime = startOfToday + (ALL_VIEW_FUTURE_DAYS + 1) * 86400000 - 1;
    return sceneJobs.filter(j => {
      if (!j.next_run_time) return true; // 暂停/无下次执行的任务始终展示
      const d = new Date(j.next_run_time);
      if (isNaN(d.getTime())) return true;
      return d.getTime() <= maxTime;
    });
  }, [sceneJobs, viewMode, expandAll, searching, showPaused]);

  // all 模式下被时间窗截掉的任务数（提示用户「还有 N 个」，对齐 tab badge 的预期）
  const hiddenCount = !searching && viewMode === "all" && !expandAll ? sceneJobs.length - visibleJobs.length : 0;
  // today 模式下属于其他日期的任务数（badge 只数今明两天，这里提示差值去哪了）
  const otherDayCount = !searching && viewMode === "today" ? sceneJobs.length - visibleJobs.length : 0;

  const dateGroups = useMemo(() => groupJobsByDate(visibleJobs), [visibleJobs]);

  // 列表视图：按下次运行时间排序
  const sortedListJobs = useMemo(() => {
    return [...visibleJobs].sort((a, b) => {
      if (!a.next_run_time && !b.next_run_time) return 0;
      if (!a.next_run_time) return 1;
      if (!b.next_run_time) return -1;
      return new Date(a.next_run_time).getTime() - new Date(b.next_run_time).getTime();
    });
  }, [visibleJobs]);

  function formatDateTime(s: string | null): string {
    if (!s) return "—";
    const d = new Date(s);
    if (isNaN(d.getTime())) return "—";
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  return (
    <TooltipProvider delay={0}>
    <div className="flex flex-col h-full bg-background text-foreground">
      <ConfirmDialog
        open={confirmState.open}
        title="删除定时任务"
        description="确定要删除这个定时任务吗？此操作无法撤销。"
        confirmLabel="删除"
        onConfirm={doRemoveJob}
        onCancel={() => setConfirmState({ open: false, id: "" })}
      />
      <ScheduleJobDialog
        open={!!detailJob}
        job={detailJob}
        onOpenChange={(o) => { if (!o) closeJobDetail(); }}
        onUpdate={updateJobFields}
        onUpdatePrompt={updateJobPrompt}
        onToggleStatus={toggleStatus}
        onTrigger={triggerJob}
        triggering={!!detailJob && triggeringId === detailJob.id}
        onOpenSession={(job) => { closeJobDetail(); navigate(`/chat/${job.session_id}`); }}
      />
      <ScheduleCreateDialog open={createOpen} scene={selectedTags.find(key => key.startsWith("scene:"))?.slice(6) || "work"}
        onCancel={() => setCreateOpen(false)} onCreate={async data => { await createSchedule(data); await loadData(); }} />
      <header onMouseDown={handleHeaderWindowMouseDown} className="relative h-12 border-b border-border bg-sidebar flex items-center px-4 justify-between shrink-0">
        <HeaderFillet />
        <h1 className="font-semibold text-lg">定时任务 (Schedules)</h1>
        <div className="flex items-center gap-2">
          <Button size="sm" onClick={() => setCreateOpen(true)}>创建任务</Button>
          {/* View mode switch: today / all */}
          <div role="group" aria-label="视图模式" className="flex items-center rounded-md border border-border overflow-hidden">
            <Button
              type="button"
              variant="ghost"
              size="xs"
              aria-pressed={viewMode === "today"}
              onClick={() => setViewMode("today")}
              className={`h-auto rounded-none px-2.5 py-1 text-xs font-normal ${
                viewMode === "today" ? "bg-primary text-primary-foreground hover:bg-primary/80 hover:text-primary-foreground" : "text-muted-foreground hover:bg-transparent hover:text-foreground"
              }`}
            >今天</Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              aria-pressed={viewMode === "all"}
              onClick={() => setViewMode("all")}
              className={`h-auto rounded-none px-2.5 py-1 text-xs font-normal ${
                viewMode === "all" ? "bg-primary text-primary-foreground hover:bg-primary/80 hover:text-primary-foreground" : "text-muted-foreground hover:bg-transparent hover:text-foreground"
              }`}
            >全部</Button>
          </div>
          {/* View layout switch: timeline / list */}
          <div role="group" aria-label="视图布局" className="flex items-center rounded-md border border-border overflow-hidden">
            <Button
              type="button"
              variant="ghost"
              size="xs"
              aria-pressed={viewLayout === "timeline"}
              onClick={() => setViewLayout("timeline")}
              className={`h-auto rounded-none px-2.5 py-1 text-xs font-normal ${
                viewLayout === "timeline" ? "bg-primary text-primary-foreground hover:bg-primary/80 hover:text-primary-foreground" : "text-muted-foreground hover:bg-transparent hover:text-foreground"
              }`}
            >时间轴</Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              aria-pressed={viewLayout === "list"}
              onClick={() => setViewLayout("list")}
              className={`h-auto rounded-none px-2.5 py-1 text-xs font-normal ${
                viewLayout === "list" ? "bg-primary text-primary-foreground hover:bg-primary/80 hover:text-primary-foreground" : "text-muted-foreground hover:bg-transparent hover:text-foreground"
              }`}
            >列表</Button>
          </div>
          <Tooltip>
            <TooltipTrigger render={<Button variant="ghost" size="icon" onClick={loadData} disabled={loading} />}>
              <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            </TooltipTrigger>
            <TooltipContent>刷新</TooltipContent>
          </Tooltip>
        </div>
      </header>

      <div className="border-b border-border px-4 py-2 flex flex-wrap items-center gap-2 shrink-0">
        <Input
          type="search"
          aria-label="搜索定时任务"
          placeholder="搜索任务名称或内容…"
          value={searchQuery}
          onChange={event => setSearchQuery(event.target.value)}
          className="max-w-md min-w-48 flex-1"
        />
        <label className="flex items-center gap-1.5 text-xs shrink-0">
          <Checkbox checked={showPaused} onCheckedChange={setShowPaused} />
          显示已暂停
        </label>
        {searching && (
          <>
            <Button variant="ghost" size="sm" onClick={() => setSearchQuery("")}>清除</Button>
            <span className="text-xs text-muted-foreground" role="status">当前筛选 {sceneJobs.length} 个匹配 · 所有日期</span>
          </>
        )}
      <div className="flex flex-wrap items-center gap-2" aria-label="标签筛选">
        <Button size="sm" variant={!selectedTags.length ? "default" : "outline"} onClick={() => setSelectedTags([])}>全部标签</Button>
        {tagOptions.map(option => {
          const active = selectedTags.includes(option.key);
          const count = filterScheduleTags(filteredJobs, [option.key]).filter(job => searching || viewMode === "all" || inTodayWindow(job) || (showPaused && job.status === "paused")).length;
          return <Button key={option.key} size="sm" variant={active ? "default" : "outline"} aria-pressed={active}
            onClick={() => setSelectedTags(prev =>
              active ? prev.filter(key => key !== option.key) : [...prev, option.key]
            )}>
            {option.label} {count}
          </Button>;
        })}
      </div>
      </div>

      {/* ── 主体：左侧时间轴 + 右侧对话记录侧栏 ── */}
      <div className="flex-1 flex overflow-hidden">
        {/* 左侧：时间轴 */}
        <ScrollArea className="flex-1 p-6">
          {/* 展开：all 模式下有被时间窗截掉的任务时显示，带剩余数量（与 tab badge 对得上） */}
          {hiddenCount > 0 && !loading && (
            <div className="pb-3 text-center">
              <Button
                type="button"
                variant="link"
                size="xs"
                onClick={() => setExpandAll(true)}
                className="h-auto p-0 text-xs font-normal text-primary hover:underline"
              >还有 {hiddenCount} 个更远期的任务，点击展开…</Button>
            </div>
          )}
          {/* today 模式：badge 只数今明两天，这里提示其余任务去了哪（一键切到全部） */}
          {otherDayCount > 0 && !loading && (
            <div className="pb-3 text-center">
              <Button
                type="button"
                variant="link"
                size="xs"
                onClick={() => setViewMode("all")}
                className="h-auto p-0 text-xs font-normal text-primary hover:underline"
              >本分类还有 {otherDayCount} 个其他日期的任务，切换到「全部」查看…</Button>
            </div>
          )}
          {loading && visibleJobs.length === 0 ? (
            <div className="flex items-center justify-center h-full pt-10">
              <Loader2 className="h-8 w-8 animate-spin text-primary" />
            </div>
          ) : visibleJobs.length === 0 ? (
            <div className="text-center text-muted-foreground pt-10">
              {searching ? "当前分类没有匹配的定时任务" : viewMode === "today" ? "今天和明天暂无定时任务" : hiddenCount > 0 ? "更远期的任务已折叠，点击上方展开" : "暂无定时任务"}
            </div>
          ) : viewLayout === "list" ? (
            /* ── Card Grid Layout ── */
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 p-0.5">
              {sortedListJobs.map(job => (
                <Card key={job.id} id={`schedule-job-${job.id}`} data-highlighted={highlightJobId === job.id ? "true" : undefined} className={`flex flex-col shadow-sm border-border/60 ${scheduleTagBackground(job.tags, job.scene)} ${job.status === "paused" ? "opacity-60" : ""} ${highlightJobId === job.id ? "ring-2 ring-primary" : ""}`}>
                  <CardHeader className="pb-3 border-b border-border/30">
                    <div className="flex justify-between items-start gap-2">
                      <CardTitle className="text-sm font-semibold leading-tight line-clamp-2 flex-1 cursor-pointer hover:text-primary/70 transition-colors" onClick={() => openJobDetail(job)} title="点击编辑">
                        {job.name}
                      </CardTitle>
                      <div className="flex items-center gap-1 shrink-0">
                        <Badge variant={job.status === "active" ? "default" : "secondary"} className="text-[9px] px-1.5 py-0 h-4">
                          {job.status === "active" ? "运行中" : "已暂停"}
                        </Badge>
                        {job.source_phase && (
                          <Badge variant="outline" className="text-[9px] px-1.5 py-0 h-4">{job.source_phase}</Badge>
                        )}
                      </div>
                    </div>
                    <CardDescription className="flex items-center gap-1.5 mt-2 text-xs">
                      <Clock className="h-3 w-3" />
                      {job.next_run_time ? formatNextRun(job.next_run_time) : "暂无下次执行"}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="pt-3 pb-2 flex-1">
                    <ScheduleTagChips tags={scheduleLabels(job)} />
                    <div className="space-y-2">
                      <div className="flex items-start gap-2 text-xs">
                        <TerminalSquare className="h-3.5 w-3.5 shrink-0 text-muted-foreground mt-0.5" />
                        <p className="text-muted-foreground line-clamp-3 leading-relaxed flex-1 cursor-pointer hover:text-foreground/70 transition-colors" onClick={() => openJobDetail(job)} title="点击编辑内容">
                          {job.prompt}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground/80 bg-muted/30 px-2 py-1 rounded">
                        <Clock className="h-3 w-3" />
                        <span className="truncate">{formatTrigger(job.trigger)}</span>
                      </div>
                      <ScheduleCostSummary cost={job.cost} />
                    </div>
                  </CardContent>
                  <CardFooter className="pt-2 pb-3 flex justify-end gap-1 border-t border-border/30 mt-auto">
                    <Tooltip>
                      <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => triggerJob(job)} disabled={triggeringId === job.id} />}>
                        {triggeringId === job.id ? <Loader2 className="h-3 w-3 animate-spin" /> : <Zap className="h-3 w-3" />}
                      </TooltipTrigger>
                      <TooltipContent>手动触发</TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => openJobDetail(job)} />}>
                        <Pencil className="h-3 w-3" />
                      </TooltipTrigger>
                      <TooltipContent>编辑</TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => navigate(`/chat/${job.session_id}`)} />}>
                        <MessageSquare className="h-3 w-3" />
                      </TooltipTrigger>
                      <TooltipContent>查看对话</TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => toggleStatus(job)} />}>
                        {job.status === "active" ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
                      </TooltipTrigger>
                      <TooltipContent>{job.status === "active" ? "暂停" : "恢复"}</TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6 text-destructive/70 hover:text-destructive" onClick={() => removeJob(job.id)} />}>
                        <Trash2 className="h-3 w-3" />
                      </TooltipTrigger>
                      <TooltipContent>删除</TooltipContent>
                    </Tooltip>
                  </CardFooter>
                </Card>
              ))}
            </div>
          ) : (
            /* ── Vertical Timeline Layout ── */
            <div className="relative pl-2">
              {/* Single continuous timeline axis line */}
              <div className="absolute left-[91px] top-0 bottom-0 w-px bg-border" />

              {dateGroups.map((group, gi) => {
                // Determine if we need a year/month label (show on first group or when month changes)
                const prevGroup = gi > 0 ? dateGroups[gi - 1] : null;
                const showYearMonth = group.key !== "no-date" && (
                  gi === 0 || !prevGroup || prevGroup.year !== group.year || prevGroup.month !== group.month
                );

                return (
                  <div key={group.key} className="relative">
                    {/* Year/Month marker — inline label, doesn't break the timeline */}
                    {showYearMonth && (
                      <div className="flex items-baseline gap-1 shrink-0 min-w-[80px] mb-2 mt-4 first:mt-0">
                        <span className="text-lg font-bold text-foreground">{group.month}月</span>
                        <span className="text-xs text-muted-foreground">{group.year}</span>
                      </div>
                    )}

                    {/* Day section */}
                    <div className="flex gap-0">
                      {/* Left: Day label area */}
                      <div className="w-[80px] shrink-0 pt-1 pl-3">
                        {group.key !== "no-date" ? (
                          <span className="text-xs font-semibold text-muted-foreground">{group.day}日</span>
                        ) : (
                          <span className="text-xs font-semibold text-muted-foreground">已暂停</span>
                        )}
                      </div>

                      {/* Center: Timeline axis + cards */}
                      <div className="relative flex-1 pb-4">
                        {/* Job items */}
                        {group.jobs.map((job, ji) => (
                          <div key={job.id} className="relative flex items-start gap-3 group mb-2 last:mb-0">
                            {/* Dot on axis */}
                            <div className={`relative z-10 mt-2.5 w-[7px] h-[7px] rounded-full shrink-0 ring-2 ring-background ${
                              job.status === "active" ? "bg-primary" : "bg-muted-foreground/40"
                            }`} />

                            {/* Time label */}
                            <span className="text-[11px] font-mono text-muted-foreground mt-2 w-[38px] shrink-0">
                              {getTimeStr(job.next_run_time)}
                            </span>

                            {/* Compact card */}
                            <div id={`schedule-job-${job.id}`} data-highlighted={highlightJobId === job.id ? "true" : undefined} className={`flex-1 min-w-0 max-w-[520px] border border-border/50 rounded-lg px-3 py-2 transition-colors hover:border-border ${scheduleTagBackground(job.tags, job.scene)} ${
                              job.status === "paused" ? "opacity-60" : ""
                            } ${highlightJobId === job.id ? "ring-2 ring-primary" : ""}`}>
                              <div className="flex items-center justify-between gap-2">
                                <div className="flex items-center gap-2 min-w-0">
                                  <span className="text-sm font-medium truncate">{job.name}</span>
                                  <Badge variant={job.status === "active" ? "default" : "secondary"} className="text-[9px] px-1.5 py-0 h-4 shrink-0">
                                    {job.status === "active" ? "运行中" : "已暂停"}
                                  </Badge>
                                  {job.source_phase && (
                                    <Badge variant="outline" className="text-[9px] px-1.5 py-0 h-4 shrink-0">{job.source_phase}</Badge>
                                  )}
                                </div>
                                {/* Actions — show on hover */}
                                <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity shrink-0">
                                  <Tooltip>
                                    <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => triggerJob(job)} disabled={triggeringId === job.id} />}>
                                      {triggeringId === job.id ? <Loader2 className="h-3 w-3 animate-spin" /> : <Zap className="h-3 w-3" />}
                                    </TooltipTrigger>
                                    <TooltipContent>手动触发</TooltipContent>
                                  </Tooltip>
                                  <Tooltip>
                                    <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => openJobDetail(job)} />}>
                                      <Pencil className="h-3 w-3" />
                                    </TooltipTrigger>
                                    <TooltipContent>编辑</TooltipContent>
                                  </Tooltip>
                                  <Tooltip>
                                    <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => navigate(`/chat/${job.session_id}`)} />}>
                                      <MessageSquare className="h-3 w-3" />
                                    </TooltipTrigger>
                                    <TooltipContent>查看对话</TooltipContent>
                                  </Tooltip>
                                  <Tooltip>
                                    <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => toggleStatus(job)} />}>
                                      {job.status === "active" ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
                                    </TooltipTrigger>
                                    <TooltipContent>{job.status === "active" ? "暂停" : "恢复"}</TooltipContent>
                                  </Tooltip>
                                  <Tooltip>
                                    <TooltipTrigger render={<Button variant="ghost" size="icon" className="h-6 w-6 text-destructive/70 hover:text-destructive" onClick={() => removeJob(job.id)} />}>
                                      <Trash2 className="h-3 w-3" />
                                    </TooltipTrigger>
                                    <TooltipContent>删除</TooltipContent>
                                  </Tooltip>
                                </div>
                              </div>
                              <div className="mt-1"><ScheduleTagChips tags={scheduleLabels(job)} /></div>
                              {/* Subtitle: trigger + prompt (clickable to edit) */}
                              <div className="mt-1 text-[11px] text-muted-foreground space-y-0.5">
                                <div className="flex items-center gap-2">
                                  <span className="shrink-0">{formatTrigger(job.trigger)}</span>
                                </div>
                                <p
                                  className="whitespace-pre-wrap break-words line-clamp-2 cursor-pointer hover:text-foreground/70 transition-colors"
                                  onClick={() => openJobDetail(job)}
                                  title="点击编辑内容"
                                >{job.prompt}</p>
                                <ScheduleCostSummary cost={job.cost} />
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </ScrollArea>

        {/* 右侧：对话记录侧栏 */}
        <div className="w-[260px] border-l border-border shrink-0 overflow-y-auto p-3 space-y-3">
          {/* 定时任务对话记录 */}
          <div className="border border-border/40 rounded-lg overflow-hidden">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-expanded={sessionsExpanded}
              className="h-auto w-full justify-start gap-2 rounded-none px-3 py-2.5 text-left text-sm font-medium hover:bg-muted/40"
              onClick={() => setSessionsExpanded(v => !v)}
            >
              {sessionsExpanded ? (
                <ChevronDown className="h-4 w-4 text-muted-foreground" />
              ) : (
                <ChevronRight className="h-4 w-4 text-muted-foreground" />
              )}
              定时任务对话 ({scheduledSessions.length})
            </Button>
            {sessionsExpanded && (
              <div className="divide-y divide-border/30 max-h-[40vh] overflow-y-auto">
                {scheduledSessions.length === 0 ? (
                  <div className="px-3 py-2.5 text-xs text-muted-foreground">暂无记录</div>
                ) : (
                  scheduledSessions.map(s => {
                    const displayTitle = scheduledSessionTitle(s.title);
                    const date = new Date(s.updated_at * 1000).toLocaleString("zh-CN", {
                      month: "2-digit", day: "2-digit",
                      hour: "2-digit", minute: "2-digit",
                    });
                    return (
                      <Button
                        key={s.id}
                        type="button"
                        variant="ghost"
                        className="h-auto w-full flex-col items-stretch justify-start gap-0 rounded-none px-3 py-2 text-left text-xs font-normal hover:bg-muted/30"
                        onClick={() => navigate(`/chat/${s.id}`)}
                      >
                        <span className="truncate text-foreground/90">{displayTitle}</span>
                        <span className="shrink-0 text-muted-foreground mt-0.5">{date}</span>
                      </Button>
                    );
                  })
                )}
              </div>
            )}
          </div>

          {/* 心跳对话记录 */}
          <div className="border border-border/40 rounded-lg overflow-hidden">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-expanded={heartbeatExpanded}
              className="h-auto w-full justify-start gap-2 rounded-none px-3 py-2.5 text-left text-sm font-medium hover:bg-muted/40"
              onClick={() => setHeartbeatExpanded(v => !v)}
            >
              {heartbeatExpanded ? (
                <ChevronDown className="h-4 w-4 text-muted-foreground" />
              ) : (
                <ChevronRight className="h-4 w-4 text-muted-foreground" />
              )}
              心跳对话 ({heartbeatSessions.length})
            </Button>
            {heartbeatExpanded && (
              <div className="divide-y divide-border/30 max-h-[40vh] overflow-y-auto">
                {heartbeatSessions.length === 0 ? (
                  <div className="px-3 py-2.5 text-xs text-muted-foreground">暂无记录</div>
                ) : (
                  heartbeatSessions.map(s => {
                    const displayTitle = s.title.startsWith("[心跳] ")
                      ? s.title.slice("[心跳] ".length)
                      : s.title.slice("[心跳]".length);
                    const date = new Date(s.updated_at * 1000).toLocaleString("zh-CN", {
                      month: "2-digit", day: "2-digit",
                      hour: "2-digit", minute: "2-digit",
                    });
                    return (
                      <Button
                        key={s.id}
                        type="button"
                        variant="ghost"
                        className="h-auto w-full flex-col items-stretch justify-start gap-0 rounded-none px-3 py-2 text-left text-xs font-normal hover:bg-muted/30"
                        onClick={() => navigate(`/chat/${s.id}`)}
                      >
                        <span className="truncate text-foreground/90">{displayTitle}</span>
                        <span className="shrink-0 text-muted-foreground mt-0.5">{date}</span>
                      </Button>
                    );
                  })
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
    </TooltipProvider>
  );
}
