"use client";

import { useEffect, useState } from "react";
import { Calendar, Clock, ListTree, Loader2, MessageSquare, Pause, Play, TerminalSquare, Zap } from "lucide-react";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";
import { Input } from "../ui/input";
import { formatNextRun, formatTrigger } from "../lib/utils";
import { joinCronSegments, splitCronInput } from "../lib/cron";
import { scheduleSceneLabel } from "../lib/schedule-tags";
import { CronSegmentsInput } from "./cron-segments-input";
import { ScheduleCostSummary, type ScheduleCostLike } from "./schedule-cost-summary";
import { MdEditor } from "./md-editor";
import { ScheduleTagsInput } from "./schedule-tags";

export interface ScheduleJobLike {
  id: string;
  name: string;
  next_run_time: string | null;
  trigger: string;
  status: "paused" | "active";
  prompt: string;
  session_id: string;
  cost?: ScheduleCostLike | null;
  category?: string;
  source_timeline?: string;
  source_phase?: string;
  scene?: string;
  tags?: string[];
  cron?: string;
  crons?: string[];
}

export interface ScheduleJobPatch {
  title?: string;
  scene?: string;
  tags?: string[];
  cron?: string;
  crons?: string[];
}

export interface ScheduleJobDialogProps {
  open: boolean;
  job: ScheduleJobLike | null;
  onOpenChange: (open: boolean) => void;
  /** 保存名称/分类/标签/定时规则；由调用方负责 toast 与列表刷新。 */
  onUpdate: (jobId: string, patch: ScheduleJobPatch) => Promise<void>;
  onUpdatePrompt: (jobId: string, prompt: string) => Promise<void>;
  onToggleStatus: (job: ScheduleJobLike) => Promise<void> | void;
  onTrigger: (job: ScheduleJobLike) => Promise<void> | void;
  onOpenSession?: (job: ScheduleJobLike) => void;
  /** 传入后显示「在列表中查看」，用于从定时会话顶部跳转到列表并定位。 */
  onFindInList?: (job: ScheduleJobLike) => void;
  triggering?: boolean;
}

/**
 * 定时任务详情/编辑弹窗：会话顶部与定时任务列表共用。
 * 展示任务全部信息（触发规则、下次执行、分类/标签、来源、成本、内容），
 * 并允许编辑名称、分类、标签、cron 与 prompt。
 */
export function ScheduleJobDialog({
  open,
  job,
  onOpenChange,
  onUpdate,
  onUpdatePrompt,
  onToggleStatus,
  onTrigger,
  onOpenSession,
  onFindInList,
  triggering = false,
}: ScheduleJobDialogProps) {
  const [name, setName] = useState("");
  const [scene, setScene] = useState("work");
  const [cronSegments, setCronSegments] = useState<string[]>([""]);
  const [tags, setTags] = useState<string[]>([]);
  const [prompt, setPrompt] = useState("");
  const [saving, setSaving] = useState(false);
  const [savingPrompt, setSavingPrompt] = useState(false);
  const [toggling, setToggling] = useState(false);

  useEffect(() => {
    if (!open || !job) return;
    setName(job.name);
    setScene(job.scene || "work");
    const initialCrons = job.crons?.length ? job.crons : splitCronInput(job.cron);
    setCronSegments(initialCrons.length > 0 ? initialCrons : [""]);
    setTags(job.tags ?? []);
    setPrompt(job.prompt ?? "");
  }, [open, job?.id]);

  if (!job) return null;

  const crons = splitCronInput(cronSegments);
  const canSave = !!name.trim() && (!job.cron || crons.length > 0);

  const save = async () => {
    if (!canSave || saving || !job) return;
    const patch: ScheduleJobPatch = { title: name.trim(), scene, tags };
    const joined = joinCronSegments(crons);
    if (job.cron && joined && joined !== job.cron) {
      patch.cron = joined;
      patch.crons = crons;
    }
    setSaving(true);
    try {
      await onUpdate(job.id, patch);
      onOpenChange(false);
    } catch {
      // 调用方已 toast/回滚，保留弹窗与用户输入。
    } finally {
      setSaving(false);
    }
  };

  const savePrompt = async () => {
    const trimmed = prompt.trim();
    if (!trimmed || savingPrompt || !job || trimmed === (job.prompt ?? "").trim()) return;
    setSavingPrompt(true);
    try {
      await onUpdatePrompt(job.id, trimmed);
    } catch {
      // 调用方已 toast/回滚。
    } finally {
      setSavingPrompt(false);
    }
  };

  const toggle = async () => {
    if (toggling) return;
    setToggling(true);
    try {
      await onToggleStatus(job);
    } catch {
      // 调用方已处理错误。
    } finally {
      setToggling(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} className="max-w-5xl sm:max-w-5xl max-h-[90vh] flex flex-col">
        <DialogHeader className="shrink-0">
          <DialogTitle>编辑定时任务</DialogTitle>
          <DialogDescription className="mt-1">
            查看任务全部信息，并编辑名称、分类、标签、定时规则与任务内容。
          </DialogDescription>
        </DialogHeader>

        {/* -mx-1 px-1：给焦点 ring 和输入框边框留出位置，避免被滚动容器裁掉 */}
        <div className="flex-1 min-h-0 overflow-y-auto space-y-4 py-2 -mx-1 px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant={job.status === "active" ? "default" : "secondary"}>
              {job.status === "active" ? "运行中" : "已暂停"}
            </Badge>
            {job.source_phase && <Badge variant="outline">{job.source_phase}</Badge>}
            {job.category && <Badge variant="outline">{job.category}</Badge>}
            <span className="text-muted-foreground font-mono">ID: {job.id}</span>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-xs text-muted-foreground">名称</label>
              <Input
                aria-label="名称"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="任务名称"
                onKeyDown={(e) => e.key === "Enter" && save()}
                autoFocus
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs text-muted-foreground">分类</label>
              <div className="flex gap-2">
                {(["work", "life"] as const).map((s) => (
                  <Button
                    key={s}
                    type="button"
                    variant={scene === s ? "default" : "outline"}
                    size="sm"
                    className="h-7 px-4"
                    onClick={() => setScene(s)}
                  >
                    {s === "work" ? "工作" : "生活"}
                  </Button>
                ))}
              </div>
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="text-xs text-muted-foreground">标签</label>
            <ScheduleTagsInput tags={tags} onChange={setTags} leadingTags={[scheduleSceneLabel(scene)]} label={false} />
          </div>

          {job.cron && (
            <div className="space-y-1.5">
              <label className="text-xs text-muted-foreground">定时规则（cron 表达式，5 段：分 时 日 月 周）</label>
              <CronSegmentsInput
                value={cronSegments}
                onChange={setCronSegments}
                placeholder="0 9 * * 1-5"
                onEnter={save}
              />
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                例：<code className="text-foreground">0 9 * * 1-5</code> 表示工作日每天 9:00；周字段 0/7=周日，1=周一 … 6=周六。
                点「添加时间段」可加多个 cron，各时间段取并集触发（如白天 <code className="text-foreground">*/5 9-18 * * *</code>、晚上 <code className="text-foreground">0 19-23 * * *</code>）。
              </p>
            </div>
          )}

          <div className="grid gap-2 rounded-lg border border-border/50 bg-muted/20 p-3 text-xs sm:grid-cols-2">
            <div className="flex items-center gap-1.5">
              <Clock className="h-3.5 w-3.5 text-muted-foreground" />
              <span className="text-muted-foreground">触发规则:</span>
              <span>{formatTrigger(job.trigger)}</span>
            </div>
            <div className="flex items-center gap-1.5">
              <Calendar className="h-3.5 w-3.5 text-muted-foreground" />
              <span className="text-muted-foreground">下次执行:</span>
              <span>{job.next_run_time ? formatNextRun(job.next_run_time) : "暂无下次执行"}</span>
            </div>
            {job.source_timeline && (
              <div className="flex items-center gap-1.5 sm:col-span-2">
                <ListTree className="h-3.5 w-3.5 text-muted-foreground" />
                <span className="text-muted-foreground">来源时间线:</span>
                <span>{job.source_timeline}</span>
              </div>
            )}
            <div className="flex items-center gap-1.5 sm:col-span-2">
              <MessageSquare className="h-3.5 w-3.5 text-muted-foreground" />
              <span className="text-muted-foreground">对话:</span>
              <code className="font-mono break-all">{job.session_id || "—"}</code>
            </div>
            <div className="sm:col-span-2">
              <ScheduleCostSummary cost={job.cost} />
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <label className="text-xs text-muted-foreground flex items-center gap-1.5">
                <TerminalSquare className="h-3.5 w-3.5" /> 任务内容（支持 Markdown）
              </label>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={savePrompt}
                disabled={savingPrompt || !prompt.trim() || prompt.trim() === (job.prompt ?? "").trim()}
              >
                {savingPrompt ? "保存中…" : "保存内容"}
              </Button>
            </div>
            <div className="flex flex-col h-[400px]">
              <MdEditor
                value={prompt}
                onChange={setPrompt}
                placeholder="输入任务内容"
                defaultMode="edit"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="outline" size="sm" onClick={toggle} disabled={toggling}>
              {job.status === "active" ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
              {toggling ? "处理中…" : job.status === "active" ? "暂停" : "恢复"}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => onTrigger(job)} disabled={triggering}>
              {triggering ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Zap className="h-3.5 w-3.5" />}
              立即触发
            </Button>
            {onOpenSession && (
              <Button type="button" variant="outline" size="sm" onClick={() => onOpenSession(job)}>
                <MessageSquare className="h-3.5 w-3.5" />
                查看对话
              </Button>
            )}
            {onFindInList && (
              <Button type="button" variant="outline" size="sm" onClick={() => onFindInList(job)}>
                <ListTree className="h-3.5 w-3.5" />
                在任务列表中定位
              </Button>
            )}
          </div>
        </div>

        <DialogFooter className="shrink-0">
          <Button variant="outline" onClick={() => onOpenChange(false)}>取消</Button>
          <Button onClick={save} disabled={!canSave || saving}>{saving ? "保存中…" : "保存"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
