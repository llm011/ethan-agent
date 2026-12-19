"use client";

import { useEffect, useState } from "react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Textarea } from "../ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "../ui/dialog";
import { ScheduleTagsInput } from "./schedule-tags";
import { CronSegmentsInput } from "./cron-segments-input";
import { joinCronSegments, splitCronInput } from "../lib/cron";
import { scheduleSceneLabel } from "../lib/schedule-tags";

export interface ScheduleCreateData {
  job_id: string;
  title: string;
  prompt: string;
  cron: string;
  crons?: string[];
  session_id: string;
  scene: string;
  tags: string[];
}

export function ScheduleCreateDialog({ open, scene, onCancel, onCreate }: {
  open: boolean; scene: string; onCancel: () => void; onCreate: (data: ScheduleCreateData) => Promise<void>;
}) {
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [cronSegments, setCronSegments] = useState<string[]>(["0 9 * * *"]);
  const [tags, setTags] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [taskScene, setTaskScene] = useState(scene);
  useEffect(() => { if (open) setTaskScene(scene); }, [open, scene]);
  async function submit() {
    setSaving(true); setError("");
    try {
      const crons = splitCronInput(cronSegments);
      await onCreate({ job_id: `task-${crypto.randomUUID()}`, title: title.trim(), prompt: prompt.trim(), cron: joinCronSegments(crons), crons, session_id: "", scene: taskScene, tags });
      setTitle(""); setPrompt(""); setCronSegments(["0 9 * * *"]); setTags([]); onCancel();
    } catch (e) { setError(e instanceof Error ? e.message : "创建失败"); }
    finally { setSaving(false); }
  }
  return <Dialog open={open} onOpenChange={value => !value && !saving && onCancel()}>
    <DialogContent showCloseButton={false}>
      <DialogHeader><DialogTitle>创建定时任务</DialogTitle></DialogHeader>
      <Input aria-label="任务名称" placeholder="任务名称" value={title} onChange={event => setTitle(event.target.value)} />
      <Textarea aria-label="任务内容" placeholder="任务内容" value={prompt} onChange={event => setPrompt(event.target.value)} />
      <CronSegmentsInput value={cronSegments} onChange={setCronSegments} />
      <p className="text-xs text-muted-foreground">Cron：分 时 日 月 周，例如 0 9 * * mon-fri；多个时间段取并集触发（如白天每 5 分钟、晚上每小时）；分类：{taskScene}</p>
      <div className="flex gap-2">{Array.from(new Set(["work", "life", scene])).map(value => <Button key={value} size="sm" variant={taskScene === value ? "default" : "outline"} onClick={() => setTaskScene(value)}>{value === "work" ? "工作" : value === "life" ? "生活" : value}</Button>)}</div>
      <ScheduleTagsInput tags={tags} onChange={setTags} leadingTags={[scheduleSceneLabel(taskScene)]} />
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <DialogFooter>
        <Button variant="outline" onClick={onCancel} disabled={saving}>取消</Button>
        <Button onClick={submit} disabled={saving || !title.trim() || !prompt.trim() || splitCronInput(cronSegments).length === 0}>{saving ? "创建中…" : "创建"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
