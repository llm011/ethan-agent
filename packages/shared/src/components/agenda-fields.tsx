"use client";

import { useState } from "react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Checkbox } from "../ui/checkbox";
import { Textarea } from "../ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../ui/select";
import type { AgendaPayload, AgendaNotificationChannel, AgendaNotificationAvailability } from "../lib/agenda";
import { orderedTags, tagColorClass } from "../lib/agenda";

const REPEAT_OPTIONS: { value: NonNullable<AgendaPayload["repeat"]>; label: string }[] = [
  { value: "none", label: "单次" },
  { value: "daily", label: "每天" },
  { value: "weekly", label: "每周" },
];

export function AgendaTagPicker({ value, tags, onChange }: { value: string[]; tags: string[]; onChange: (tags: string[]) => void }) {
  const [newTag, setNewTag] = useState("");
  const add = () => {
    if (!newTag.trim()) return;
    onChange(orderedTags([...value, newTag]));
    setNewTag("");
  };
  const move = (index: number, step: number) => {
    const next = [...value];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    onChange(next);
  };
  return <fieldset className="space-y-2">
    <legend className="text-xs font-medium">标签（首标签决定卡片背景）</legend>
    <div className="flex flex-wrap gap-1">
      {value.map((tag, i) => <div key={tag} className={`flex items-center rounded px-2 py-1 text-xs ${tagColorClass(tag)}`}>
        <span>{tag}</span>
        <Button type="button" variant="ghost" size="icon-xs" aria-label={`前移 ${tag}`} disabled={i === 0} onClick={() => move(i, -1)} className="ml-2 size-4 rounded-sm p-0 text-xs hover:bg-transparent">←</Button>
        <Button type="button" variant="ghost" size="icon-xs" aria-label={`后移 ${tag}`} disabled={i === value.length - 1} onClick={() => move(i, 1)} className="ml-1 size-4 rounded-sm p-0 text-xs hover:bg-transparent">→</Button>
        <Button type="button" variant="ghost" size="icon-xs" aria-label={`移除 ${tag}`} onClick={() => onChange(value.filter(t => t !== tag))} className="ml-2 size-4 rounded-sm p-0 text-xs hover:bg-transparent">×</Button>
      </div>)}
    </div>
    <div className="flex flex-wrap gap-1">{tags.filter(t => !value.includes(t)).map(tag => <Button type="button" variant="outline" size="xs" key={tag} onClick={() => onChange([...value, tag])} className="rounded px-2 py-1 text-xs">+ {tag}</Button>)}</div>
    <div className="flex gap-2"><Input aria-label="新标签" placeholder="创建标签" value={newTag} onChange={e => setNewTag(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); add(); } }} /><Button type="button" variant="outline" onClick={add} disabled={!newTag.trim()}>加入</Button></div>
  </fieldset>;
}

export function AgendaChannels({ value, onChange, availability, onSettings }: { value: AgendaNotificationChannel[]; onChange: (channels: AgendaNotificationChannel[]) => void; availability?: AgendaNotificationAvailability; onSettings: () => void }) {
  return <fieldset className="space-y-2">
    <legend className="text-xs font-medium">通知渠道（可多选，至少选择一个）</legend>
    {(["desktop", "lark"] as const).map(channel => {
      const status = availability?.[channel];
      const label = channel === "desktop" ? "Desktop 桌面" : "飞书";
      return <div key={channel} className="text-xs">
        <label className="flex items-center gap-2"><Checkbox checked={value.includes(channel)} onCheckedChange={checked => onChange(checked ? [...value, channel] : value.filter(c => c !== channel))} />{label}<span className={status?.available ? "text-green-700 dark:text-green-400" : "text-muted-foreground"}>{status ? (status.available ? "可用" : "不可用") : "状态未知"}</span></label>
        {status && !status.available && <p className="mt-1 text-muted-foreground">{status.reason || (channel === "desktop" ? "请打开 Desktop 接收桌面通知；不影响保存日程。" : "请先配置飞书渠道。")}</p>}
      </div>;
    })}
    <Button type="button" variant="link" size="sm" onClick={onSettings} className="h-auto p-0 text-xs text-primary underline">打开通知渠道设置</Button>
  </fieldset>;
}

export function AgendaFields({ value, onChange, tags, availability, onSettings }: { value: AgendaPayload; onChange: (value: AgendaPayload) => void; tags: string[]; availability?: AgendaNotificationAvailability; onSettings: () => void }) {
  const patch = (p: Partial<AgendaPayload>) => onChange({ ...value, ...p });
  return <div className="space-y-3">
    <Input aria-label="日程标题" placeholder="要做什么？" value={value.title} onChange={e => patch({ title: e.target.value })} />
    <Input aria-label="提醒时间" type="datetime-local" value={value.when.replace(" ", "T").slice(0, 16)} onChange={e => patch({ when: e.target.value.replace("T", " ") })} />
    <div className="flex items-center gap-2 text-xs">
      <label htmlFor="agenda-repeat">重复</label>
      <Select
        value={value.repeat || "none"}
        items={REPEAT_OPTIONS}
        onValueChange={(next) => {
          if (next == null) return;
          patch({ repeat: next, weekdays: next === "weekly" ? value.weekdays || [] : [] });
        }}
      >
        <SelectTrigger id="agenda-repeat" size="sm" className="w-[92px]">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {REPEAT_OPTIONS.map((o) => (
            <SelectItem key={o.value} value={o.value} className="text-xs">
              {o.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
    {value.repeat === "weekly" && <div className="flex gap-2">{["一", "二", "三", "四", "五", "六", "日"].map((day, i) => <label key={day} className="text-xs flex items-center gap-1"><Checkbox checked={(value.weekdays || []).includes(i + 1)} onCheckedChange={checked => patch({ weekdays: checked ? [...(value.weekdays || []), i + 1] : (value.weekdays || []).filter(d => d !== i + 1) })} />{day}</label>)}</div>}
    <Textarea aria-label="日程描述" placeholder="描述（可选）" value={value.note || ""} onChange={e => patch({ note: e.target.value })} />
    <AgendaTagPicker value={value.tags || []} tags={tags} onChange={tags => patch({ tags })} />
    <AgendaChannels value={value.notification_channels || []} onChange={notification_channels => patch({ notification_channels })} availability={availability} onSettings={onSettings} />
  </div>;
}
