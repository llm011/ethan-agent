"use client";

import { useRef, useState } from "react";
import type { AgendaEvent } from "@/lib/api-misc";
import type { AgendaPayload, AgendaNotificationChannel, AgendaNotificationAvailability } from "@ethan/shared/lib/agenda";
import { validateAgendaPayload } from "@ethan/shared/lib/agenda";
import { AgendaFields } from "@ethan/shared/components/agenda-fields";
import { Button } from "@ethan/shared/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@ethan/shared/ui/dialog";

function initialDraft(event: AgendaEvent | null, channels: AgendaNotificationChannel[]): AgendaPayload {
  if (event) return { title: event.title, when: event.when.replace("T", " ").slice(0, 16), note: event.note, repeat: event.repeat, weekdays: event.weekdays || [], tags: event.tags || [], notification_channels: event.notification_channels ?? ["desktop"] };
  const d = new Date(Date.now() + 3600000);
  d.setMinutes(0, 0, 0);
  const when = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:00`;
  return { title: "", when, note: "", repeat: "none", weekdays: [], tags: [], notification_channels: [...channels] };
}

export function EventDialog({ open, editing, onConfirm, onCancel, tags, channels, availability, onSettings }: {
  open: boolean; editing: AgendaEvent | null; onConfirm: (draft: AgendaPayload) => Promise<void>; onCancel: () => void;
  tags: string[]; channels: AgendaNotificationChannel[]; availability?: AgendaNotificationAvailability; onSettings: () => void;
}) {
  const [draft, setDraft] = useState<AgendaPayload>(() => initialDraft(editing, channels));
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const pending = useRef(false);
  const submit = async () => {
    if (pending.current) return;
    const payload = { ...draft, title: draft.title.trim() };
    const validation = validateAgendaPayload(payload);
    if (validation) { setError(validation); return; }
    pending.current = true; setSaving(true); setError("");
    try { await onConfirm(payload); onCancel(); } catch (e) { setError(e instanceof Error ? e.message : "保存失败，请重试"); } finally { pending.current = false; setSaving(false); }
  };
  return <Dialog open={open} onOpenChange={o => { if (!o && !saving) onCancel(); }}>
    <DialogContent className="max-w-lg max-h-[85vh] overflow-y-auto" showCloseButton={!saving}>
      <DialogHeader><DialogTitle>{editing ? "编辑日程" : "添加日程"}</DialogTitle><DialogDescription>按所选渠道提醒；不可用渠道不会自动替换为其他渠道。</DialogDescription></DialogHeader>
      <fieldset disabled={saving}><AgendaFields value={draft} onChange={setDraft} tags={tags} availability={availability} onSettings={onSettings} /></fieldset>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <DialogFooter><Button variant="outline" onClick={onCancel} disabled={saving}>取消</Button><Button onClick={submit} disabled={saving}>{saving ? "保存中…" : editing ? "保存" : "添加"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
