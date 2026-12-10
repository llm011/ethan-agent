/** Shared agenda contracts and pure helpers; no network or notification side effects. */
export type AgendaRepeat = "none" | "daily" | "weekly";
export type AgendaStatus = "pending" | "fired" | "missed" | "done";
export type AgendaCompletion = "not_started" | "done" | "partial" | "abandoned";
export type AgendaNotificationChannel = "desktop" | "lark";
export type AgendaNotificationAvailability = Partial<Record<AgendaNotificationChannel, { available: boolean; reason?: string }>>;

export interface AgendaPayload {
  title: string;
  when: string;
  note?: string;
  short_title?: string;
  repeat?: AgendaRepeat;
  weekdays?: number[];
  tags?: string[];
  notification_channels?: AgendaNotificationChannel[];
}
export type AgendaPatch = Partial<AgendaPayload & { completion: AgendaCompletion }>;
export interface AgendaEvent extends AgendaPayload {
  id: string;
  note: string;
  repeat: AgendaRepeat;
  weekdays: number[];
  status: AgendaStatus;
  completion?: AgendaCompletion;
  created_at: string;
  updated_at: string;
  next_run_time?: string | null;
}
export interface AgendaData {
  enabled: boolean;
  events: AgendaEvent[];
  notification_availability?: AgendaNotificationAvailability;
  default_notification_channels?: AgendaNotificationChannel[];
}
export interface AgendaBatchResult { ok: boolean; events: AgendaEvent[] }
export type AgendaTagFilter = { kind: "all" } | { kind: "tag"; tag: string } | { kind: "untagged" };

/** Trim and deduplicate, preserving first occurrence (the first tag owns the background). */
export function orderedTags(tags: readonly string[]): string[] {
  return [...new Set(tags.map(tag => tag.trim()).filter(Boolean))];
}
export function matchesTagFilter(event: { tags?: readonly string[] }, filter: AgendaTagFilter): boolean {
  const tags = orderedTags(event.tags ?? []);
  return filter.kind === "all" || (filter.kind === "untagged" ? tags.length === 0 : tags.includes(filter.tag.trim()));
}

// Literal classes are discoverable by both Tailwind scanners.
const TAG_COLORS = [
  "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200",
  "bg-violet-100 text-violet-800 dark:bg-violet-950 dark:text-violet-200",
  "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200",
  "bg-cyan-100 text-cyan-800 dark:bg-cyan-950 dark:text-cyan-200",
  "bg-orange-100 text-orange-800 dark:bg-orange-950 dark:text-orange-200",
  "bg-lime-100 text-lime-800 dark:bg-lime-950 dark:text-lime-200",
  "bg-teal-100 text-teal-800 dark:bg-teal-950 dark:text-teal-200",
  "bg-indigo-100 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-200",
  "bg-fuchsia-100 text-fuchsia-800 dark:bg-fuchsia-950 dark:text-fuchsia-200",
  "bg-slate-100 text-slate-800 dark:bg-slate-950 dark:text-slate-200",
] as const;
export function tagColorClass(tag: string): string {
  let hash = 2166136261;
  for (const char of tag.trim()) hash = Math.imul(hash ^ char.codePointAt(0)!, 16777619);
  return TAG_COLORS[(hash >>> 0) % TAG_COLORS.length];
}

const PAYLOAD_KEYS = new Set(["title", "when", "note", "short_title", "repeat", "weekdays", "tags", "notification_channels"]);
function validWhen(value: unknown): boolean {
  if (typeof value !== "string") return false;
  const match = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(value);
  if (!match) return false;
  const [, y, m, d, h, min] = match.map(Number);
  if (y < 1 || m < 1 || m > 12 || d < 1 || h > 23 || min > 59) return false;
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
  return d <= [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1];
}
/** Return a field-specific error, or null. Dates are local wall time, not Date.parse. */
export function validateAgendaPayload(payload: unknown): string | null {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return "event: 必须是对象";
  const item = payload as Record<string, unknown>;
  const unknown = Object.keys(item).find(key => !PAYLOAD_KEYS.has(key));
  if (unknown) return `${unknown}: 不支持的字段`;
  if (typeof item.title !== "string" || !item.title.trim()) return "title: 标题不能为空";
  if (!validWhen(item.when)) return "when: 必须是有效的 YYYY-MM-DD HH:MM 本地时间";
  for (const key of ["note", "short_title"]) {
    if (item[key] !== undefined && typeof item[key] !== "string") return `${key}: 必须是字符串`;
  }
  if (item.repeat !== undefined && !["none", "daily", "weekly"].includes(item.repeat as string)) return "repeat: 仅支持 none/daily/weekly";
  if (item.weekdays !== undefined && (!Array.isArray(item.weekdays) || item.weekdays.some(day => !Number.isInteger(day) || day < 1 || day > 7))) return "weekdays: 必须是 1–7 的整数数组";
  if (item.repeat === "weekly" && (!Array.isArray(item.weekdays) || !item.weekdays.length)) return "weekdays: weekly 需要至少一个星期（1–7）";
  if (Array.isArray(item.weekdays) && item.weekdays.length && item.repeat !== "weekly") return "weekdays: 仅 weekly 可设置，避免丢失星期信息";
  if (item.tags !== undefined && (!Array.isArray(item.tags) || item.tags.some(tag => typeof tag !== "string" || !tag.trim()))) return "tags: 必须是非空字符串数组";
  if (item.notification_channels !== undefined && (!Array.isArray(item.notification_channels) || !item.notification_channels.length || item.notification_channels.some(channel => channel !== "desktop" && channel !== "lark"))) return "notification_channels: 请至少选择 desktop/lark 中的一个渠道；省略字段使用默认渠道";
  return null;
}

export interface AgendaBatchIssue { line: number; message: string }
export class AgendaBatchParseError extends Error {
  readonly issues: AgendaBatchIssue[];
  constructor(issues: AgendaBatchIssue[]) {
    super(issues.map(issue => issue.line === 0 ? issue.message : `第 ${issue.line} 行/项：${issue.message}`).join("\n"));
    this.name = "AgendaBatchParseError";
    this.issues = issues;
  }
}
function splitList(value: string): string[] {
  if (!value.trim()) return [];
  // Keep empty list members so validation reports mistakes rather than dropping them.
  return value.split(/[,，]/).map(part => part.trim());
}
/**
 * Atomic parser (1–100 events). JSON must be an array of AgendaPayload objects.
 * Text: 时间|标题[|描述[|标签[|渠道]]] per nonblank line; lists use commas.
 * Omitted fields inherit defaults; blank tags/notes override defaults, but explicit empty channels are invalid.
 * Every invalid row is reported; no partial result is returned.
 */
export function parseAgendaBatch(text: string, defaults: Partial<AgendaPayload> = {}): AgendaPayload[] {
  const issues: AgendaBatchIssue[] = [];
  const rows: { line: number; value: unknown }[] = [];
  const trimmed = text.trim();
  if (!trimmed) throw new AgendaBatchParseError([{ line: 0, message: "请输入至少一个日程" }]);
  if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
    let value: unknown;
    try { value = JSON.parse(trimmed); }
    catch (error) { throw new AgendaBatchParseError([{ line: 0, message: `JSON: ${(error as Error).message}` }]); }
    if (!Array.isArray(value)) throw new AgendaBatchParseError([{ line: 0, message: "JSON: 必须是数组" }]);
    value.forEach((entry, index) => rows.push({ line: index + 1, value: entry }));
  } else {
    text.split(/\r?\n/).forEach((line, index) => {
      if (!line.trim()) return;
      const parts = line.split("|").map(part => part.trim());
      if (parts.length < 2 || parts.length > 5) {
        issues.push({ line: index + 1, message: "格式应为 时间|标题|描述|标签|渠道（2–5 列）；内容不能包含 |" });
        rows.push({ line: index + 1, value: null });
        return;
      }
      const [when, title, note, tags, channels] = parts;
      rows.push({ line: index + 1, value: {
        when, title,
        ...(note !== undefined ? { note } : {}),
        ...(tags !== undefined ? { tags: splitList(tags) } : {}),
        ...(channels !== undefined ? { notification_channels: splitList(channels) } : {}),
      } });
    });
  }
  if (rows.length < 1 || rows.length > 100) issues.push({ line: 0, message: `日程数量须为 1–100，当前 ${rows.length}` });
  const events: AgendaPayload[] = [];
  for (const row of rows) {
    if (row.value === null && issues.some(issue => issue.line === row.line)) continue;
    if (!row.value || typeof row.value !== "object" || Array.isArray(row.value)) {
      issues.push({ line: row.line, message: "event: 必须是对象" });
      continue;
    }
    const item = { ...defaults, ...row.value };
    const error = validateAgendaPayload(item);
    if (error) { issues.push({ line: row.line, message: error }); continue; }
    const event = item as AgendaPayload;
    events.push({
      ...event, title: event.title.trim(), when: event.when.replace("T", " "),
      ...(event.tags !== undefined ? { tags: orderedTags(event.tags) } : {}),
      ...(event.notification_channels !== undefined ? { notification_channels: [...new Set(event.notification_channels)] } : {}),
      ...(event.weekdays !== undefined ? { weekdays: [...new Set(event.weekdays)].sort((a, b) => a - b) } : {}),
    });
  }
  if (issues.length) throw new AgendaBatchParseError(issues);
  return events;
}
