"use client";

import { useRef, useState } from "react";
import { addAgendaBatchTags, renameAgendaTag, deleteAgendaTag } from "@/lib/api-misc";
import { AgendaTagPicker } from "@ethan/shared/components/agenda-fields";
import { Button } from "@ethan/shared/ui/button";
import { Input } from "@ethan/shared/ui/input";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@ethan/shared/ui/dialog";

export function AgendaTagDialog({ mode, tags, ids, onCancel, onUpdated }: { mode: "manage" | "batch" | null; tags: string[]; ids: string[]; onCancel: () => void; onUpdated: () => Promise<void> }) {
  const [selected, setSelected] = useState<string[]>([]);
  const [renames, setRenames] = useState<Map<string, string>>(() => new Map());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const run = async (action: () => Promise<unknown>) => {
    if (pending.current) return;
    pending.current = true; setBusy(true); setError("");
    try { await action(); await onUpdated(); } catch (e) { setError(e instanceof Error ? e.message : "操作失败"); } finally { pending.current = false; setBusy(false); }
  };
  return <Dialog open={mode !== null} onOpenChange={open => { if (!open && !busy) { setError(""); onCancel(); } }}>
    <DialogContent className="max-w-lg max-h-[80vh] overflow-y-auto" showCloseButton={!busy}>
      <DialogHeader><DialogTitle>{mode === "batch" ? `为 ${ids.length} 条日程添加标签` : "管理标签"}</DialogTitle><DialogDescription>标签按顺序保留；改名或删除标签不会删除日程。</DialogDescription></DialogHeader>
      <fieldset disabled={busy} className="space-y-3">{mode === "batch" ? <AgendaTagPicker value={selected} tags={tags} onChange={setSelected} /> : tags.length ? tags.map(tag => <div key={tag} className="flex items-center gap-2">
        <span className="text-xs min-w-16 break-all">{tag}</span><Input aria-label={`改名 ${tag}`} value={renames.get(tag) ?? tag} onChange={e => setRenames(r => new Map(r).set(tag, e.target.value))} />
        <Button variant="outline" disabled={!renames.get(tag)?.trim() || renames.get(tag)?.trim() === tag} onClick={() => run(() => renameAgendaTag(tag, (renames.get(tag) ?? tag).trim()))}>改名</Button>
        <Button variant="ghost" onClick={() => { if (window.confirm(`删除标签「${tag}」？日程会保留。`)) void run(() => deleteAgendaTag(tag)); }}>删除</Button>
      </div>) : <p className="text-xs text-muted-foreground">暂无标签，可在编辑日程时创建。</p>}</fieldset>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      <DialogFooter><Button variant="outline" disabled={busy} onClick={onCancel}>关闭</Button>{mode === "batch" && <Button disabled={busy || !selected.length || !ids.length} onClick={() => run(async () => { await addAgendaBatchTags(ids, selected); setSelected([]); onCancel(); })}>{busy ? "保存中…" : "添加标签"}</Button>}</DialogFooter>
    </DialogContent>
  </Dialog>;
}
