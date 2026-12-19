"use client";

import { useEffect, useState } from "react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Textarea } from "../ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "../ui/dialog";
import { ScheduleTagsInput } from "./schedule-tags";
import { CronSegmentsInput } from "./cron-segments-input";
import { joinCronSegments, splitCronInput, validateCronSegments } from "../lib/cron";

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
  const cronValidation = validateCronSegments(cronSegments);
  async function submit() {
    const crons = splitCronInput(cronSegments);
    if (cronValidation.hasErrors) {
      setError(cronValidation.overlaps[0]?.message || cronValidation.errors.find(Boolean) || "cron 表达式无效");
      return;
    }
    setSaving(true); setError("");
    try {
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
      <p className="text-xs text-muted-foreground">Cron：分 时 日 月 周，例如 0 9 * * mon-fri（周字段用 mon-sun 名称，数字 0=周一 … 6=周日，7 不支持）；多个时间段取并集触发（如白天每 5 分钟、晚上每小时），时间段之间不能重叠。</p>
      <ScheduleTagsInput
        tags={tags}
        onChange={setTags}
        scene={taskScene}
        onSceneChange={setTaskScene}
        sceneOptions={Array.from(new Set(["work", "life", scene]))}
      />
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <DialogFooter>
        <Button variant="outline" onClick={onCancel} disabled={saving}>取消</Button>
        <Button onClick={submit} disabled={saving || !title.trim() || !prompt.trim() || splitCronInput(cronSegments).length === 0 || cronValidation.hasErrors}>{saving ? "创建中…" : "创建"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
