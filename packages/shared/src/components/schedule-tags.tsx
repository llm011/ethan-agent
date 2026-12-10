"use client";

import { useState } from "react";
import { Badge } from "../ui/badge";
import { Input } from "../ui/input";
import { normalizeScheduleTags, validateScheduleTags } from "../lib/schedule-tags";

export function ScheduleTagChips({ tags = [] }: { tags?: string[] }) {
  return <div className="flex flex-wrap gap-1">
    {normalizeScheduleTags(tags).map(tag => <Badge key={tag} variant="outline" className="text-[10px] break-all whitespace-normal">{tag}</Badge>)}
  </div>;
}

export function ScheduleTagsInput({ tags, onChange }: { tags: string[]; onChange: (tags: string[]) => void }) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = () => {
    const next = normalizeScheduleTags([...tags, draft]);
    const issue = validateScheduleTags(next);
    setError(issue);
    if (!issue) { onChange(next); setDraft(""); }
  };
  return <div className="space-y-1.5">
    <label className="text-xs text-muted-foreground">标签（最多 10 个，每个 32 字）</label>
    <div className="flex flex-wrap gap-1">
      {tags.map(tag => <button key={tag} type="button" aria-label={`移除标签 ${tag}`} onClick={() => onChange(tags.filter(value => value !== tag))}>
        <Badge variant="outline" className="break-all whitespace-normal">{tag} ×</Badge>
      </button>)}
    </div>
    <div className="flex gap-2">
      <Input aria-label="新增任务标签" placeholder="输入标签，按 Enter 添加" value={draft} onChange={event => setDraft(event.target.value)} onKeyDown={event => {
        if (event.key === "Enter") { event.preventDefault(); add(); }
      }} />
      <button type="button" className="text-xs shrink-0" onClick={add} disabled={!draft.trim()}>添加</button>
    </div>
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
  </div>;
}
