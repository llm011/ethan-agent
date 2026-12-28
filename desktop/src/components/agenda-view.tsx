import React, { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { addHandler, removeHandler } from "@/lib/desktop-ws";
import {
  AgendaEvent, AgendaCompletion, fetchAgenda, createAgendaEvent, updateAgendaEvent,
  createAgendaBatch, fetchAgendaTags, setAgendaPreferences,
  deleteAgendaEvent, setAgendaEnabled,
} from "@/lib/api-misc";
import { Badge } from "@ethan/shared/ui/badge";
import { HeaderFillet } from "@/components/header-fillet";
import { Button } from "@ethan/shared/ui/button";
import { Loader2, RefreshCw, Trash2, Pencil, Plus, BellRing, ChevronLeft, ChevronRight, MessageCircle } from "lucide-react";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@ethan/shared/ui/dropdown-menu";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@ethan/shared/ui/dialog";
import { Input } from "@ethan/shared/ui/input";
import { Checkbox } from "@ethan/shared/ui/checkbox";
import { Switch } from "@ethan/shared/ui/switch";
import { EventDialog } from "./agenda-event-dialog";
import { AgendaBatchDialog } from "./agenda-batch-dialog";
import { AgendaTagDialog } from "./agenda-tag-dialog";
import { AgendaChannels } from "@ethan/shared/components/agenda-fields";
import { tagColorClass, matchesTagFilter } from "@ethan/shared/lib/agenda";
import type { AgendaPayload, AgendaNotificationChannel, AgendaNotificationAvailability, AgendaTagFilter } from "@ethan/shared/lib/agenda";

// ── Helpers ─────────────────────────────────────────────────────

const WEEKDAY_LABELS = ["一", "二", "三", "四", "五", "六", "日"];

function repeatLabel(ev: AgendaEvent): string {
  if (ev.repeat === "daily") return "每天";
  if (ev.repeat === "weekly") {
    const days = (ev.weekdays || []).slice().sort((a, b) => a - b).map(d => `周${WEEKDAY_LABELS[d - 1] || d}`).join("、");
    return days || "每周";
  }
  return "";
}

function parseWhen(when: string): Date | null {
  const m = when.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!m) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]));
  return isNaN(d.getTime()) ? null : d;
}

function dateKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function startOfMonth(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), 1);
}

function getISOWeekday(d: Date): number {
  return d.getDay() === 0 ? 7 : d.getDay();
}

interface DateGroup {
  key: string;
  day: number;
  month: number;
  year: number;
  isToday: boolean;
  isPast: boolean;
  events: (AgendaEvent & { _sort?: number })[];
}

function groupEventsByDate(events: AgendaEvent[]): DateGroup[] {
  const todayKey = dateKey(new Date());
  const map = new Map<string, DateGroup>();

  for (const ev of events) {
    const d = (ev.status === "pending" && ev.next_run_time)
      ? new Date(ev.next_run_time)
      : parseWhen(ev.when);
    if (!d || isNaN(d.getTime())) continue;
    const key = dateKey(d);
    if (!map.has(key)) {
      map.set(key, {
        key, day: d.getDate(), month: d.getMonth() + 1, year: d.getFullYear(),
        isToday: key === todayKey,
        isPast: key < todayKey,
        events: [],
      });
    }
    map.get(key)!.events.push({ ...ev, _sort: d.getTime() });
  }

  const groups = Array.from(map.values()).sort((a, b) => a.key.localeCompare(b.key));
  for (const g of groups) {
    g.events.sort((a, b) => (a._sort ?? 0) - (b._sort ?? 0));
  }
  return groups;
}

// ── 当前时间指示器 ─────────────────────────────────────────────────

function useNow(intervalMs = 1000): Date {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}

const NowIndicator = React.forwardRef<HTMLDivElement, { now: Date }>(function NowIndicator({ now }, ref) {
  const timeStr = now.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  return (
    <div ref={ref} className="relative flex items-center gap-0 my-1 -ml-[3px]">
      <div className="w-[7px] h-[7px] rounded-full bg-red-500 shrink-0 z-10" />
      <div className="flex-1 h-px bg-red-500/70" />
      <span className="text-[9px] font-mono text-red-500 ml-1.5 shrink-0 tabular-nums">{timeStr}</span>
    </div>
  );
});

// ── 月历导航组件 ─────────────────────────────────────────────────

function MonthCalendar({ currentDate, eventDates, onSelectDate }: {
  currentDate: Date;
  eventDates: Set<string>;
  onSelectDate: (key: string) => void;
}) {
  const [displayMonth, setDisplayMonth] = useState(() => startOfMonth(currentDate));
  const todayKey = dateKey(new Date());

  const daysInMonth = new Date(displayMonth.getFullYear(), displayMonth.getMonth() + 1, 0).getDate();
  const firstWeekday = getISOWeekday(displayMonth); // 1=Mon

  const cells: (Date | null)[] = [];
  for (let i = 1; i < firstWeekday; i++) cells.push(null);
  for (let d = 1; d <= daysInMonth; d++) {
    cells.push(new Date(displayMonth.getFullYear(), displayMonth.getMonth(), d));
  }

  const prevMonth = () => setDisplayMonth(new Date(displayMonth.getFullYear(), displayMonth.getMonth() - 1, 1));
  const nextMonth = () => setDisplayMonth(new Date(displayMonth.getFullYear(), displayMonth.getMonth() + 1, 1));
  const goToday = () => {
    setDisplayMonth(startOfMonth(new Date()));
    onSelectDate(todayKey);
  };

  const selectedKey = dateKey(currentDate);

  return (
    <div className="px-3 py-3 shrink-0">
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-1">
          <Button type="button" variant="ghost" size="icon-xs" onClick={prevMonth} aria-label="上个月" className="size-5 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-muted-foreground">
            <ChevronLeft className="h-3.5 w-3.5" />
          </Button>
          <span className="text-xs font-medium min-w-[70px] text-center">
            {displayMonth.getFullYear()}年{displayMonth.getMonth() + 1}月
          </span>
          <Button type="button" variant="ghost" size="icon-xs" onClick={nextMonth} aria-label="下个月" className="size-5 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-muted-foreground">
            <ChevronRight className="h-3.5 w-3.5" />
          </Button>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="xs"
          onClick={goToday}
          className="h-auto px-1.5 py-0.5 text-[10px] font-medium text-primary hover:bg-primary/10 hover:text-primary/80"
        >
          今天
        </Button>
      </div>
      <div className="grid grid-cols-7 gap-0">
        {WEEKDAY_LABELS.map(w => (
          <div key={w} className="text-center text-[9px] text-muted-foreground py-0.5">{w}</div>
        ))}
        {cells.map((date, i) => {
          if (!date) return <div key={`empty-${i}`} />;
          const key = dateKey(date);
          const isToday = key === todayKey;
          const isSelected = key === selectedKey;
          const hasEvent = eventDates.has(key);
          return (
            <Button
              key={key}
              type="button"
              variant="ghost"
              size="icon-sm"
              onClick={() => onSelectDate(key)}
              aria-pressed={isSelected}
              className={`relative flex h-7 w-full flex-col items-center justify-center rounded text-[11px] transition-colors ${
                isSelected
                  ? "bg-primary text-primary-foreground hover:bg-primary/80"
                  : isToday
                    ? "bg-primary/10 text-primary font-semibold hover:bg-primary/10"
                    : "hover:bg-muted text-foreground"
              }`}
            >
              {date.getDate()}
              {hasEvent && (
                <span className={`absolute bottom-0.5 w-1 h-1 rounded-full ${
                  isSelected ? "bg-primary-foreground" : "bg-primary"
                }`} />
              )}
            </Button>
          );
        })}
      </div>
    </div>
  );
}

// ── 完成状态切换组件 ─────────────────────────────────────────────

const COMPLETION_OPTIONS: { value: AgendaCompletion; label: string; icon: string; color: string }[] = [
  { value: "not_started", label: "未开始", icon: "○", color: "text-muted-foreground" },
  { value: "partial", label: "完成部分", icon: "◐", color: "text-amber-500" },
  { value: "done", label: "已完成", icon: "●", color: "text-green-500" },
  { value: "abandoned", label: "废弃", icon: "✕", color: "text-red-400" },
];

function CompletionToggle({ event, onChange }: { event: AgendaEvent; onChange: (c: AgendaCompletion) => void }) {
  const current = COMPLETION_OPTIONS.find(o => o.value === (event.completion || "not_started")) || COMPLETION_OPTIONS[0];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        className={`shrink-0 w-5 h-5 flex items-center justify-center rounded hover:bg-muted transition-colors text-sm leading-none ${current.color}`}
        title={current.label}
      >
        {current.icon}
      </DropdownMenuTrigger>
      <DropdownMenuContent side="bottom" align="start" className="min-w-[120px]">
        {COMPLETION_OPTIONS.map(opt => (
          <DropdownMenuItem
            key={opt.value}
            className={`text-xs gap-2 ${opt.value === current.value ? "font-medium" : ""}`}
            onClick={() => onChange(opt.value)}
          >
            <span className={opt.color}>{opt.icon}</span>
            {opt.label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// ── 主视图 ───────────────────────────────────────────────────────

const STATUS_BADGE: Record<string, { label: string; variant: "default" | "secondary" | "destructive" | "outline" }> = {
  pending: { label: "待提醒", variant: "default" },
  fired: { label: "已提醒", variant: "secondary" },
  missed: { label: "已错过", variant: "destructive" },
  done: { label: "已完成", variant: "outline" },
};

// 「拆解该安排」：生成发给新对话的 prompt（ChatView 挂载时消费 sessionStorage 中的 pending prompt）
const PENDING_PROMPT_KEY = "ethan:pending-prompt";

function buildBreakdownPrompt(ev: AgendaEvent): string {
  const lines = ["帮我拆解并准备这个日程安排：", "", `【安排】${ev.title}`];
  if (ev.note) lines.push(`【描述】${ev.note}`);
  lines.push(
    "",
    "请总结并从我的知识库中收集整理与这个安排相关的资料：",
    "1. 汇总相关笔记和资料的要点；",
    "2. 相关资料如有链接，用 markdown 链接格式列出；",
    "3. 最后给出一份简短的行动指引（分步骤），帮我快速上手这件事。"
  );
  return lines.join("\n");
}

export function AgendaView() {
  const navigate = useNavigate();
  const [events, setEvents] = useState<AgendaEvent[]>([]);
  const [filter, setFilter] = useState<AgendaTagFilter>({ kind: "all" });
  const [tags, setTags] = useState<string[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [batchOpen, setBatchOpen] = useState(false);
  const [tagMode, setTagMode] = useState<"manage" | "batch" | null>(null);
  const [channels, setChannels] = useState<AgendaNotificationChannel[]>(["desktop"]);
  const [availability, setAvailability] = useState<AgendaNotificationAvailability>();
  const [pageError, setPageError] = useState("");
  const [preferencesOpen, setPreferencesOpen] = useState(false);
  const [preferencesBusy, setPreferencesBusy] = useState(false);
  const [preferenceDraft, setPreferenceDraft] = useState<AgendaNotificationChannel[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [selectedDate, setSelectedDate] = useState<Date>(new Date());
  const [confirmState, setConfirmState] = useState<{ open: boolean; id: string }>({ open: false, id: "" });
  const [dialogState, setDialogState] = useState<{ open: boolean; editing: AgendaEvent | null }>({ open: false, editing: null });
  const [abandonState, setAbandonState] = useState<{ open: boolean; event: AgendaEvent | null; text: string }>({ open: false, event: null, text: "" });
  const [togglingEnabled, setTogglingEnabled] = useState(false);
  const scrolledToToday = useRef(false);
  const timelineRef = useRef<HTMLDivElement>(null);
  const groupRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const nowIndicatorRef = useRef<HTMLDivElement>(null);
  const now = useNow();

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchAgenda();
      setEvents(data.events);
      setEnabled(data.enabled);
      setAvailability(data.notification_availability);
      setChannels(data.default_notification_channels ?? ["desktop"]);
      setSelectedIds(ids => ids.filter(id => data.events.some(e => e.id === id)));
      const catalog = await fetchAgendaTags();
      const allTags = Array.from(new Set([...catalog, ...data.events.flatMap(e => e.tags || [])]));
      setTags(allTags);
      setFilter(f => f.kind === "tag" && !allTags.includes(f.tag) ? { kind: "all" } : f);
      setPageError("");
    } catch (e) {
      setPageError(e instanceof Error ? e.message : "加载日程失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void Promise.resolve().then(loadData); }, [loadData]);

  useEffect(() => {
    const handler = (method: string) => { if (method === "agenda_changed") void loadData(); };
    addHandler(handler);
    return () => removeHandler(handler);
  }, [loadData]);

  const visibleEvents = useMemo(() => events.filter(e => matchesTagFilter(e, filter)), [events, filter]);
  const dateGroups = useMemo(() => groupEventsByDate(visibleEvents), [visibleEvents]);

  const eventDates = useMemo(() => {
    const set = new Set<string>();
    for (const ev of visibleEvents) {
      const d = (ev.status === "pending" && ev.next_run_time)
        ? new Date(ev.next_run_time)
        : parseWhen(ev.when);
      if (d && !isNaN(d.getTime())) set.add(dateKey(d));
    }
    return set;
  }, [visibleEvents]);

  const scrollToDate = useCallback((key: string) => {
    const el = groupRefs.current.get(key);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      // 如果目标日期没有事件，滚动到最近的有事件的日期
      const sorted = dateGroups.map(g => g.key).sort();
      const closest = sorted.find(k => k >= key) || sorted[sorted.length - 1];
      if (closest) {
        const closestEl = groupRefs.current.get(closest);
        closestEl?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  }, [dateGroups]);

  // 首次加载完成后自动滚到当前时间指示器（红线）并垂直居中
  useEffect(() => {
    if (!loading && dateGroups.length > 0 && !scrolledToToday.current) {
      scrolledToToday.current = true;
      requestAnimationFrame(() => {
        if (nowIndicatorRef.current) {
          nowIndicatorRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
        } else {
          const todayKey = dateKey(new Date());
          scrollToDate(todayKey);
        }
      });
    }
  }, [loading, dateGroups, scrollToDate]);

  const handleSelectDate = (key: string) => {
    const parts = key.split("-").map(Number);
    setSelectedDate(new Date(parts[0], parts[1] - 1, parts[2]));
    scrollToDate(key);
  };

  const toggleEnabled = async (next: boolean) => {
    setEnabled(next);
    setTogglingEnabled(true);
    try {
      await setAgendaEnabled(next);
    } catch (e) {
      console.error("Failed to toggle agenda enabled", e);
      setEnabled(!next);
    } finally {
      setTogglingEnabled(false);
    }
  };

  const submitEvent = async (draft: AgendaPayload) => {
    if (dialogState.editing) await updateAgendaEvent(dialogState.editing.id, draft);
    else await createAgendaEvent(draft);
    await loadData();
  };
  const submitBatch = async (rows: AgendaPayload[]) => {
    const result = await createAgendaBatch(rows);
    if (!result.ok) throw new Error("批量添加失败");
    await loadData();
  };
  const openSettings = () => navigate("/settings/channels");
  const savePreferences = async () => {
    setPreferencesBusy(true);
    try { await setAgendaPreferences(preferenceDraft); setChannels(preferenceDraft); setPreferencesOpen(false); }
    catch (e) { setPageError(e instanceof Error ? e.message : "保存默认渠道失败"); }
    finally { setPreferencesBusy(false); }
  };

  const doSetCompletion = async (ev: AgendaEvent, completion: AgendaCompletion) => {
    if (completion === "abandoned") {
      setAbandonState({ open: true, event: ev, text: "" });
      return;
    }
    setEvents(prev => prev.map(e => e.id === ev.id ? { ...e, completion } : e));
    try {
      await updateAgendaEvent(ev.id, { completion });
      await loadData();
    } catch (e) {
      console.error("Failed to update completion", e);
      await loadData();
    }
  };

  const doConfirmAbandon = async () => {
    const ev = abandonState.event;
    if (!ev) return;
    const newTitle = abandonState.text.trim() || ev.title;
    setAbandonState({ open: false, event: null, text: "" });
    setEvents(prev => prev.map(e => e.id === ev.id ? { ...e, completion: "abandoned", title: newTitle } : e));
    try {
      await updateAgendaEvent(ev.id, { completion: "abandoned", title: newTitle });
      await loadData();
    } catch (e) {
      console.error("Failed to abandon event", e);
      await loadData();
    }
  };

  const doRemove = async () => {
    const id = confirmState.id;
    setConfirmState({ open: false, id: "" });
    setEvents(prev => prev.filter(e => e.id !== id));
    try {
      await deleteAgendaEvent(id);
    } catch (e) {
      console.error("Failed to delete agenda event", e);
      await loadData();
    }
  };

  // 拆解该安排：把 prompt 存入 sessionStorage，跳到新对话页由 ChatView 自动发送
  const startBreakdownChat = (ev: AgendaEvent) => {
    try {
      sessionStorage.setItem(PENDING_PROMPT_KEY, buildBreakdownPrompt(ev));
    } catch {
      // sessionStorage 不可用（极端情况）时降级为 URL 参数
      navigate(`/chat/new?q=${encodeURIComponent(buildBreakdownPrompt(ev))}`);
      return;
    }
    navigate("/chat/new");
  };

  return (
    <div className="flex flex-col h-full bg-background text-foreground">
      <ConfirmDialog
        open={confirmState.open}
        title="删除日程"
        description="确定要删除这个日程吗？此操作无法撤销。"
        confirmLabel="删除"
        onConfirm={doRemove}
        onCancel={() => setConfirmState({ open: false, id: "" })}
      />
      <AgendaBatchDialog open={batchOpen} onCancel={() => setBatchOpen(false)} onConfirm={submitBatch} tags={tags} channels={channels} availability={availability} onSettings={openSettings} />
      <AgendaTagDialog mode={tagMode} tags={tags} ids={selectedIds} onCancel={() => setTagMode(null)} onUpdated={loadData} />
      <Dialog open={preferencesOpen} onOpenChange={o => { if (!preferencesBusy) setPreferencesOpen(o); }}>
        <DialogContent showCloseButton={!preferencesBusy}><DialogHeader><DialogTitle>默认通知渠道</DialogTitle><DialogDescription>用于之后新建的日程，不会改变旧日程。</DialogDescription></DialogHeader>
          <fieldset disabled={preferencesBusy}><AgendaChannels value={preferenceDraft} onChange={setPreferenceDraft} availability={availability} onSettings={openSettings} /></fieldset>
          <DialogFooter><Button disabled={preferencesBusy} onClick={savePreferences}>{preferencesBusy ? "保存中…" : "保存默认"}</Button></DialogFooter>
        </DialogContent>
      </Dialog>
      {dialogState.open && <EventDialog
        tags={tags} channels={channels} availability={availability} onSettings={openSettings}
        open={dialogState.open}
        editing={dialogState.editing}
        onConfirm={submitEvent}
        onCancel={() => setDialogState({ open: false, editing: null })}
      />}
      <Dialog open={abandonState.open} onOpenChange={(o: boolean) => !o && setAbandonState({ open: false, event: null, text: "" })}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>废弃日程</DialogTitle>
            <DialogDescription>这个时间段实际做了什么？将覆盖原日程标题。</DialogDescription>
          </DialogHeader>
          <div className="py-2">
            <Input
              value={abandonState.text}
              onChange={(e) => setAbandonState(s => ({ ...s, text: e.target.value }))}
              placeholder={abandonState.event?.title || "实际做了什么..."}
              autoFocus
              onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && doConfirmAbandon()}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAbandonState({ open: false, event: null, text: "" })}>取消</Button>
            <Button onClick={doConfirmAbandon}>确认废弃</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <header className="relative h-12 border-b border-border bg-sidebar flex items-center px-4 justify-between shrink-0">
        <HeaderFillet />
        <h1 className="font-semibold text-lg">日程 (Agenda)</h1>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => setBatchOpen(true)}>批量添加</Button>
          <Button size="sm" variant="outline" onClick={() => setDialogState({ open: true, editing: null })}>
            <Plus className="h-3.5 w-3.5 mr-1.5" /> 添加
          </Button>
          <Button variant="ghost" size="icon" onClick={loadData} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          </Button>
        </div>
      </header>

      <div className="border-b px-4 py-2 flex flex-wrap items-center gap-2">
        <Button size="sm" variant={filter.kind === "all" ? "default" : "outline"} onClick={() => setFilter({ kind: "all" })}>全部标签</Button>
        <Button size="sm" variant={filter.kind === "untagged" ? "default" : "outline"} onClick={() => setFilter({ kind: "untagged" })}>未分类</Button>
        {tags.map(tag => <Button key={tag} type="button" variant="ghost" size="xs" aria-pressed={filter.kind === "tag" && filter.tag === tag} onClick={() => setFilter({ kind: "tag", tag })} className={`h-auto rounded px-2 py-1 text-xs font-normal hover:opacity-80 ${tagColorClass(tag)} ${filter.kind === "tag" && filter.tag === tag ? "ring-2 ring-primary" : ""}`}>{tag}</Button>)}
        <Button size="sm" variant="ghost" onClick={() => setTagMode("manage")}>管理标签</Button>
        <Button size="sm" variant="ghost" onClick={() => { setPreferenceDraft([...channels]); setPreferencesOpen(true); }}>默认通知</Button>
        <label className="text-xs flex items-center gap-1.5">
          <Checkbox
            checked={visibleEvents.length > 0 && visibleEvents.every(e => selectedIds.includes(e.id))}
            indeterminate={
              visibleEvents.some(e => selectedIds.includes(e.id))
              && visibleEvents.some(e => !selectedIds.includes(e.id))
            }
            onCheckedChange={checked => setSelectedIds(ids => checked ? Array.from(new Set([...ids, ...visibleEvents.map(e => e.id)])) : ids.filter(id => !visibleEvents.some(ev => ev.id === id)))}
          />
          勾选当前筛选
        </label>
        {selectedIds.length > 0 && <><Button size="sm" variant="outline" onClick={() => setTagMode("batch")}>为 {selectedIds.length} 条添加标签</Button><Button type="button" variant="ghost" size="xs" className="h-auto p-0 text-xs font-normal text-muted-foreground hover:bg-transparent hover:text-foreground" onClick={() => setSelectedIds([])}>清空勾选</Button></>}
      </div>
      {pageError && <p role="alert" className="px-4 py-2 text-xs text-destructive">{pageError}</p>}
      {/* 左右布局：左侧时间轴（主体） + 右侧月历 */}
      <div className="flex flex-1 min-h-0">
        {/* 左侧：时间轴 */}
        <div ref={timelineRef} className="flex-1 overflow-y-auto p-4 pt-3 min-w-0">
          {loading && events.length === 0 ? (
            <div className="flex items-center justify-center h-full pt-10">
              <Loader2 className="h-8 w-8 animate-spin text-primary" />
            </div>
          ) : dateGroups.length === 0 ? (
            <div className="text-center text-muted-foreground pt-10">
              当前筛选暂无日程，点击右上角「添加」创建
            </div>
          ) : (
            <div className="relative pl-2">
              <div className="absolute left-[91px] top-0 bottom-0 w-px bg-border" />
              {dateGroups.map((group, gi) => {
                const prevGroup = gi > 0 ? dateGroups[gi - 1] : null;
                const showYearMonth = gi === 0 || !prevGroup || prevGroup.year !== group.year || prevGroup.month !== group.month;
                return (
                  <div
                    key={group.key}
                    className="relative"
                    ref={(el) => { if (el) groupRefs.current.set(group.key, el); }}
                  >
                    {showYearMonth && (
                      <div className="flex items-baseline gap-1 shrink-0 min-w-[80px] mb-2 mt-4 first:mt-0">
                        <span className="text-lg font-bold text-foreground">{group.month}月</span>
                        <span className="text-xs text-muted-foreground">{group.year}</span>
                      </div>
                    )}
                    <div className="flex gap-0 min-w-0">
                      <div className="w-[80px] shrink-0 pt-1 flex items-baseline gap-1.5">
                        <span className="text-xs font-semibold text-muted-foreground">{group.day}日</span>
                        {group.isToday && (
                          <span className="text-[10px] text-primary font-medium">今天</span>
                        )}
                      </div>
                      <div className="relative flex-1 min-w-0 pb-4">
                        {(() => {
                          const nowTs = now.getTime();
                          let nowInserted = false;
                          const items: React.ReactNode[] = [];
                          for (const ev of group.events) {
                            const d = (ev.status === "pending" && ev.next_run_time)
                              ? new Date(ev.next_run_time)
                              : parseWhen(ev.when);
                            const evTs = d && !isNaN(d.getTime()) ? d.getTime() : 0;
                            if (group.isToday && !nowInserted && evTs > nowTs) {
                              items.push(<NowIndicator key="__now__" ref={nowIndicatorRef} now={now} />);
                              nowInserted = true;
                            }
                            const timeStr = d && !isNaN(d.getTime())
                              ? d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
                              : "--:--";
                            const badge = STATUS_BADGE[ev.status] || STATUS_BADGE.pending;
                            const rep = repeatLabel(ev);
                            items.push(
                              <div key={ev.id} className="relative flex items-start gap-3 group mb-2 last:mb-0">
                                <div className={`relative z-10 mt-2.5 w-[7px] h-[7px] rounded-full shrink-0 ring-2 ring-background ${
                                  ev.status === "pending" ? "bg-primary" : ev.status === "missed" ? "bg-destructive" : "bg-muted-foreground/40"
                                }`} />
                                <span className="text-[11px] font-mono text-muted-foreground mt-2 w-[38px] shrink-0">{timeStr}</span>
                                <div className={`flex-1 min-w-0 ${ev.tags?.[0] ? tagColorClass(ev.tags[0]) : ""} border border-border/50 rounded-lg px-3 py-2 transition-colors hover:border-border hover:bg-muted/20 ${
                                  (ev.completion === "done" || ev.completion === "abandoned") ? "opacity-60" : ""
                                }`}>
                                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                                    <div className="flex items-center gap-2 min-w-0 flex-1 basis-40">
                                      <span className={`min-w-0 text-sm font-medium truncate ${
                                        ev.completion === "done" ? "line-through text-muted-foreground" :
                                        ev.completion === "abandoned" ? "line-through text-red-400/70" : ""
                                      }`}>{ev.title}</span>
                                      <Badge variant={badge.variant} className="text-[9px] px-1.5 py-0 h-4 shrink-0">{badge.label}</Badge>
                                      {rep && (
                                        <Badge variant="outline" className="text-[9px] px-1.5 py-0 h-4 shrink-0">{rep}</Badge>
                                      )}
                                    </div>
                                    <div className="flex flex-wrap items-center justify-end gap-1 max-w-full shrink-0">
                                      <Checkbox
                                        aria-label={`勾选日程 ${ev.title}`}
                                        checked={selectedIds.includes(ev.id)}
                                        onCheckedChange={checked => setSelectedIds(ids => checked ? [...ids, ev.id] : ids.filter(id => id !== ev.id))}
                                        className="shrink-0"
                                      />
                                      <CompletionToggle event={ev} onChange={(c) => void doSetCompletion(ev, c)} />
                                      <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity">
                                        <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => startBreakdownChat(ev)} title="拆解该安排">
                                          <MessageCircle className="h-3 w-3" />
                                        </Button>
                                        <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => setDialogState({ open: true, editing: ev })} title="编辑">
                                          <Pencil className="h-3 w-3" />
                                        </Button>
                                        <Button variant="ghost" size="icon" className="h-6 w-6 text-destructive/70 hover:text-destructive" onClick={() => setConfirmState({ open: true, id: ev.id })} title="删除">
                                          <Trash2 className="h-3 w-3" />
                                        </Button>
                                      </div>
                                    </div>
                                  </div>
                                  <div className="mt-1 flex flex-wrap gap-1">{(ev.tags || []).map(tag => <Button key={tag} type="button" variant="ghost" size="xs" onClick={() => setFilter({ kind: "tag", tag })} className={`h-auto rounded px-1.5 py-0.5 text-[10px] font-normal hover:opacity-80 ${tagColorClass(tag)}`}>{tag}</Button>)}<span className="text-[10px] text-muted-foreground">{(ev.notification_channels || []).map(c => c === "desktop" ? "桌面" : "飞书").join(" · ") || "不通知"}</span></div>
                                  {ev.note && (
                                    <p className="mt-1 text-[11px] text-muted-foreground whitespace-pre-wrap break-words line-clamp-2">{ev.note}</p>
                                  )}
                                </div>
                              </div>
                            );
                          }
                          if (group.isToday && !nowInserted) {
                            items.push(<NowIndicator key="__now__" ref={nowIndicatorRef} now={now} />);
                          }
                          return items;
                        })()}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 右侧：月历 + Agent 开关 */}
        <div className="w-[220px] shrink-0 border-l border-border flex flex-col">
          <MonthCalendar
            currentDate={selectedDate}
            eventDates={eventDates}
            onSelectDate={handleSelectDate}
          />
          <div className="px-3 py-2 flex items-center justify-between gap-2 mt-auto border-t border-border">
            <div className="flex items-center gap-1.5 min-w-0">
              <BellRing className="h-3 w-3 shrink-0 text-muted-foreground" />
              <span className="text-[10px] text-muted-foreground truncate">Agent 工具</span>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              {togglingEnabled && <Loader2 className="h-2.5 w-2.5 animate-spin text-muted-foreground" />}
              <Switch
                aria-label="启用日程提醒"
                checked={enabled}
                disabled={togglingEnabled}
                onCheckedChange={(next) => void toggleEnabled(next)}
                className="shrink-0"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
