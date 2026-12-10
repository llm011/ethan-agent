"use client";

import { useRef, useState } from "react";
import type { AgendaPayload, AgendaNotificationChannel, AgendaNotificationAvailability } from "@ethan/shared/lib/agenda";
import { parseAgendaBatch, validateAgendaPayload } from "@ethan/shared/lib/agenda";
import { AgendaFields } from "@ethan/shared/components/agenda-fields";
import { Button } from "@ethan/shared/ui/button";
import { Textarea } from "@ethan/shared/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@ethan/shared/ui/dialog";

export function AgendaBatchDialog({ open, onCancel, onConfirm, tags, channels, availability, onSettings }: {
  open: boolean; onCancel: () => void; onConfirm: (events: AgendaPayload[]) => Promise<void>;
  tags: string[]; channels: AgendaNotificationChannel[]; availability?: AgendaNotificationAvailability; onSettings: () => void;
}) {
  const [text, setText] = useState("");
  const [rows, setRows] = useState<AgendaPayload[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = useRef(false);
  const preview = () => {
    try { setRows(parseAgendaBatch(text, { notification_channels: channels })); setError(""); } catch (e) { setRows([]); setError(e instanceof Error ? e.message : "导入格式错误"); }
  };
  const submit = async () => {
    if (pending.current) return;
    if (!rows.length || rows.length > 100) { setError("请预览 1–100 条日程"); return; }
    for (let i = 0; i < rows.length; i++) { const issue = validateAgendaPayload(rows[i]); if (issue) { setError(`第 ${i + 1} 条：${issue}`); return; } }
    pending.current = true; setSaving(true); setError("");
    try { await onConfirm(rows); setRows([]); setText(""); onCancel(); } catch (e) { setError(e instanceof Error ? e.message : "批量添加失败，请重试"); } finally { pending.current = false; setSaving(false); }
  };
  return <Dialog open={open} onOpenChange={o => { if (!o && !saving) onCancel(); }}>
    <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" showCloseButton={!saving}>
      <DialogHeader><DialogTitle>批量添加日程</DialogTitle><DialogDescription>最多 100 条。预览并逐条编辑后，一次提交。</DialogDescription></DialogHeader>
      <p className="text-xs text-muted-foreground">每行：时间|标题|描述|标签|渠道；标签和渠道用英文逗号分隔。时间必须为 YYYY-MM-DD HH:mm。渠道 desktop,lark；渠道列留空会报错，省略渠道列使用默认渠道。JSON 使用单条 payload 的数组：title、when、note、tags、notification_channels；渠道数组不可为空，省略字段使用默认渠道。</p>
      <p className="text-xs text-muted-foreground">聊天截图：请在对话中发送截图并要求批量建立日程，Agent 会通过 agenda_add 的 events 参数一次创建，无需在此上传。</p>
      <Textarea aria-label="批量导入文本" disabled={saving} value={text} onChange={e => { setText(e.target.value); setRows([]); }} className="min-h-28" placeholder={'2026-08-10 09:00|项目会议|准备资料|工作,项目 A|desktop,lark\n[{"when":"2026-08-11 10:00","title":"复盘","tags":["项目 A"],"notification_channels":["desktop"]}]'} />
      <Button variant="outline" onClick={preview} disabled={saving || !text.trim()}>生成预览</Button>
      <fieldset disabled={saving} className="space-y-4">{rows.map((row, i) => <section key={i} className="rounded border p-3 space-y-2">
        <div className="flex justify-between"><h3 className="text-sm font-medium">第 {i + 1} 条</h3><button type="button" onClick={() => setRows(r => r.filter((_, index) => index !== i))} className="text-xs text-destructive">移除</button></div>
        <AgendaFields value={row} onChange={value => setRows(r => r.map((old, index) => index === i ? value : old))} tags={tags} availability={availability} onSettings={onSettings} />
      </section>)}</fieldset>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <DialogFooter><Button variant="outline" onClick={onCancel} disabled={saving}>取消</Button><Button onClick={submit} disabled={saving || !rows.length}>{saving ? "提交中…" : `一次添加 ${rows.length} 条`}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
