"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Calendar, Clock, ListTree, Loader2, MessageSquare, Pause, Play, TerminalSquare, Zap } from "lucide-react";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";
import { Input } from "../ui/input";
import { formatNextRun, formatTrigger } from "../lib/utils";
import { joinCronSegments, splitCronInput, validateCronSegments } from "../lib/cron";
import { CronSegmentsInput } from "./cron-segments-input";
import { ScheduleCostSummary, type ScheduleCostLike } from "./schedule-cost-summary";
import { WysiwygMarkdownEditor } from "./wysiwyg-markdown-editor";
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

function InfoTile({ icon, label, value }: { icon: ReactNode; label: string; value: ReactNode }) {
  return (
    <div className="min-w-0 space-y-0.5">
      <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        {icon}
        {label}
      </div>
      <div className="text-xs break-words">{value}</div>
    </div>
  );
}

/**
 * 定时任务详情/编辑弹窗：会话顶部与定时任务列表共用。
 * 展示任务全部信息（触发规则、下次执行、场景/自定义标签、来源、成本、内容），
 * 并允许编辑名称、场景（点击场景标签切换）、自定义标签、cron 与 prompt。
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
  const cronValidation = validateCronSegments(cronSegments);
  const canSave = !!name.trim() && (!job.cron || (crons.length > 0 && !cronValidation.hasErrors));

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
        <DialogHeader className="-mx-4 -mt-4 shrink-0 space-y-1.5 border-b border-border/50 bg-muted/30 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <DialogTitle className="text-base">编辑定时任务</DialogTitle>
            <Badge variant={job.status === "active" ? "default" : "secondary"}>
              {job.status === "active" ? "运行中" : "已暂停"}
            </Badge>
            {job.source_phase && <Badge variant="outline">{job.source_phase}</Badge>}
          </div>
          <DialogDescription className="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[11px]">
            <span className="break-all text-muted-foreground">ID: {job.id}</span>
            {job.category && <span className="font-sans text-muted-foreground/80">· {job.category}</span>}
          </DialogDescription>
        </DialogHeader>

        {/* -mx-1 px-1：给焦点 ring 和输入框边框留出位置，避免被滚动容器裁掉 */}
        <div className="flex-1 min-h-0 overflow-y-auto space-y-4 py-2 -mx-1 px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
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
            <label className="text-xs text-muted-foreground">标签</label>
            <ScheduleTagsInput
              tags={tags}
              onChange={setTags}
              scene={scene}
              onSceneChange={setScene}
              sceneOptions={Array.from(new Set(["work", "life", job.scene || "work"]))}
              label={false}
            />
          </div>

          {job.cron && (
            <div className="space-y-1.5">
              <label className="text-xs text-muted-foreground">定时规则（cron 表达式，5 段：分 时 日 月 周）</label>
              <CronSegmentsInput
                value={cronSegments}
                onChange={setCronSegments}
                placeholder="0 9 * * mon-fri"
                onEnter={save}
              />
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                例：<code className="text-foreground">0 9 * * mon-fri</code> 表示工作日每天 9:00；周字段用 mon-sun 名称，数字 0=周一 … 6=周日（7 不支持）。
                点「添加时间段」可加多个 cron，各时间段取并集触发（如白天 <code className="text-foreground">*/5 9-18 * * *</code>、晚上 <code className="text-foreground">0 19-23 * * *</code>）；多个时间段之间不能重叠，否则无法保存。
              </p>
            </div>
          )}

          <div className="space-y-3 rounded-lg border border-border/50 bg-muted/20 p-3">
            <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2">
              <InfoTile icon={<Clock className="h-3.5 w-3.5" />} label="触发规则" value={formatTrigger(job.trigger)} />
              <InfoTile icon={<Calendar className="h-3.5 w-3.5" />} label="下次执行" value={job.next_run_time ? formatNextRun(job.next_run_time) : "暂无下次执行"} />
              {job.source_timeline && <InfoTile icon={<ListTree className="h-3.5 w-3.5" />} label="来源时间线" value={job.source_timeline} />}
              <InfoTile
                icon={<MessageSquare className="h-3.5 w-3.5" />}
                label="对话"
                value={<code className="font-mono break-all">{job.session_id || "—"}</code>}
              />
            </div>
            <div className="border-t border-border/50 pt-3">
              <ScheduleCostSummary cost={job.cost} />
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <label className="text-xs text-muted-foreground flex items-center gap-1.5">
                <TerminalSquare className="h-3.5 w-3.5" /> 任务内容（支持 Markdown）
              </label>
              <span className="ml-auto mr-2 text-xs text-muted-foreground">{prompt.length} 字符</span>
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
            <div className="flex flex-col h-[400px] overflow-y-auto">
              <WysiwygMarkdownEditor
                value={prompt}
                onChange={setPrompt}
                placeholder="输入任务内容"
                ariaLabel="编辑任务内容"
                minHeight={320}
              />
            </div>
          </div>

        </div>

        <DialogFooter className="shrink-0">
          <div className="flex flex-wrap items-center gap-2 sm:mr-auto">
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
          <Button variant="outline" onClick={() => onOpenChange(false)}>取消</Button>
          <Button onClick={save} disabled={!canSave || saving}>{saving ? "保存中…" : "保存"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
