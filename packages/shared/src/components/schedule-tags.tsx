"use client";

import { useState } from "react";
import { Check, Plus, X } from "lucide-react";
import { Badge } from "../ui/badge";
import { Input } from "../ui/input";
import { normalizeScheduleTags, scheduleSceneLabel, scheduleTagColor, validateScheduleTags } from "../lib/schedule-tags";
import { toast } from "./toaster";

export function ScheduleTagChips({ tags = [] }: { tags?: string[] }) {
  return <div className="flex flex-wrap gap-1">
    {normalizeScheduleTags(tags).map(tag => <Badge key={tag} variant="outline" className={`text-[10px] break-all whitespace-normal border-border/50 ${scheduleTagColor(tag)}`}>{tag}</Badge>)}
  </div>;
}

/**
 * 标签编辑：场景标签（传 scene/onSceneChange 时可直接点击切换）+ 自定义标签 + 末尾的「+」chip。
 * 点 + 原地展开输入框，✓/Enter 提交，✕/Escape 取消；重名时 toast 提示。
 */
export function ScheduleTagsInput({ tags, onChange, scene, onSceneChange, sceneOptions, leadingTags = [], label = true }: {
  tags: string[];
  onChange: (tags: string[]) => void;
  /** 传入 scene + onSceneChange 时把场景作为可点击的标签渲染，替代独立的分类按钮。 */
  scene?: string;
  onSceneChange?: (scene: string) => void;
  sceneOptions?: string[];
  leadingTags?: string[];
  label?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const sceneEnabled = scene !== undefined && onSceneChange !== undefined;
  const options = sceneEnabled ? (sceneOptions?.length ? sceneOptions : ["work", "life"]) : [];
  const reserved = normalizeScheduleTags([
    ...leadingTags,
    ...(sceneEnabled ? [...options.map(scheduleSceneLabel), scheduleSceneLabel(scene)] : []),
  ]);

  const start = () => {
    setDraft("");
    setEditing(true);
  };
  const cancel = () => {
    setEditing(false);
    setDraft("");
  };
  const submit = () => {
    const value = draft.trim();
    if (!value) { cancel(); return; }
    const current = normalizeScheduleTags([...reserved, ...tags]);
    if (current.includes(value)) {
      toast.info(`标签「${value}」已存在`);
      return;
    }
    const next = normalizeScheduleTags([...tags, value]);
    const issue = validateScheduleTags(next);
    if (issue) {
      toast.error(issue);
      return;
    }
    onChange(next);
    cancel();
  };

  return <div className="space-y-1.5">
    {label && <label className="text-xs text-muted-foreground">标签（最多 10 个，每个 32 字）</label>}
    <div className="flex flex-wrap items-center gap-1">
      {sceneEnabled ? options.map(option => {
        const optionLabel = scheduleSceneLabel(option);
        const active = option === scene;
        return <button
          key={`scene:${option}`}
          type="button"
          aria-pressed={active}
          title="切换分类"
          onClick={() => onSceneChange(option)}
          className={`rounded-4xl transition ${active ? "ring-2 ring-primary/40 ring-offset-1 ring-offset-popover" : "opacity-55 hover:opacity-90"}`}
        >
          <Badge variant="outline" className={`text-[10px] border-border/50 ${scheduleTagColor(optionLabel)}`}>{optionLabel}</Badge>
        </button>;
      }) : normalizeScheduleTags(leadingTags).map(tag => (
        <Badge key={`leading:${tag}`} variant="outline" className={`text-[10px] break-all whitespace-normal border-border/50 ${scheduleTagColor(tag)}`}>{tag}</Badge>
      ))}
      {tags.map(tag => <button key={tag} type="button" aria-label={`移除标签 ${tag}`} title="点击移除" onClick={() => onChange(tags.filter(value => value !== tag))}>
        <Badge variant="outline" className={`text-[10px] break-all whitespace-normal border-border/50 ${scheduleTagColor(tag)}`}>
          <span>{tag}</span><X className="h-2.5 w-2.5 opacity-60" aria-hidden="true" />
        </Badge>
      </button>)}
      {editing ? (
        <span className="inline-flex items-center gap-1">
          <Input
            autoFocus
            aria-label="新增任务标签"
            placeholder="标签名"
            value={draft}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key === "Enter") { event.preventDefault(); event.stopPropagation(); submit(); }
              else if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); cancel(); }
            }}
            className="h-5 w-28 rounded-4xl px-2 py-0 text-[11px]"
          />
          <button type="button" aria-label="确认添加标签" title="添加" className="inline-flex h-5 w-5 items-center justify-center rounded-full text-emerald-600 hover:bg-emerald-500/10 dark:text-emerald-400" onClick={submit}>
            <Check className="h-3.5 w-3.5" />
          </button>
          <button type="button" aria-label="取消添加标签" title="取消" className="inline-flex h-5 w-5 items-center justify-center rounded-full text-muted-foreground hover:bg-muted" onClick={cancel}>
            <X className="h-3.5 w-3.5" />
          </button>
        </span>
      ) : (
        <button
          type="button"
          aria-label="添加标签"
          title="添加标签"
          onClick={start}
          className="inline-flex h-5 w-5 items-center justify-center rounded-full border border-dashed border-border text-muted-foreground transition-colors hover:border-primary hover:text-primary"
        >
          <Plus className="h-3 w-3" />
        </button>
      )}
    </div>
  </div>;
}
