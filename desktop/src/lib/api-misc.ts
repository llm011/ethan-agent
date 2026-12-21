/** 杂项 API（Schedule/BackgroundTasks/Knowledge/Poll/Logs/Skills/Onboarding/Channels/Docs/APIKeys）。 */

import { fetchWithTimeout, getApiUrl, headers } from "./api-base";
import { bustCache } from "./local-cache";
import type { SessionInfo } from "./api-sessions";

// ── Schedule ──────────────────────────────────────────────────────

export type ScheduleCategory = "one_off" | "recurring" | "timeline";

export interface ScheduleCost {
  window_days: number;
  run_count: number;
  input_tokens: number;
  cache_tokens: number;
  cache_hit_rate: number | null; // percentage, not fraction
  average_steps: number | null;
  usage_run_count: number;
  attribution: "message";
  unattributed_runs: number; // profile-wide; never assigned by title/session
}

export interface ScheduleJob {
  id: string;
  name: string;
  next_run_time: string | null;
  trigger: string;
  status: "paused" | "active";
  prompt: string;
  session_id: string;
  cost?: ScheduleCost | null;
  category: ScheduleCategory;
  source_timeline?: string;
  source_phase?: string;
  scene?: string;
  tags?: string[];
  cron?: string;  // 原始 cron 表达式（仅 recurring 的 cron 任务有；供编辑框预填）
  crons?: string[];  // 多段 cron（并集触发）；旧任务可能只有 cron 字符串
}

export async function fetchSchedules(): Promise<ScheduleJob[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(data => data.jobs.map((j: any) => ({ ...j, name: j.title || j.name || j.id, tags: j.tags ?? [] })));
}

export interface ScheduleCreate {
  job_id: string;
  title: string;
  prompt: string;
  cron: string;
  crons?: string[];
  session_id: string;
  scene: string;
  tags: string[];
}

export async function createSchedule(data: ScheduleCreate): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule`, {
    method: "POST", headers: headers(), body: JSON.stringify(data),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(typeof err.detail === "string" ? err.detail : `创建失败 (${res.status})`);
  }
}

export async function deleteSchedule(jobId: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "DELETE",
    headers: headers()
  });
  if (!res.ok) throw new Error("Failed");
}

export async function patchSchedule(jobId: string, state: "paused" | "active"): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ state })
  });
  if (!res.ok) throw new Error("Failed");
}

export async function renameSchedule(jobId: string, name: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ title: name })
  });
  if (!res.ok) throw new Error("Failed");
}

export async function updateSchedulePrompt(jobId: string, prompt: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ prompt })
  });
  if (!res.ok) throw new Error("Failed");
}

export async function updateScheduleCron(jobId: string, cron: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ cron })
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
}

export interface ScheduleUpdate {
  title?: string;
  tags?: string[];
  scene?: string;
  cron?: string;
  crons?: string[];
}

export async function updateSchedule(jobId: string, patch: ScheduleUpdate): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch)
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
}

export async function triggerSchedule(jobId: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/${jobId}/trigger`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error((err && err.detail) || `Failed (${res.status})`);
  }
}

// ── Agenda（日程） ────────────────────────────────────────────────

export * from "@ethan/shared/lib/agenda";
import type {
  AgendaData, AgendaEvent, AgendaPayload, AgendaPatch, AgendaBatchResult,
  AgendaNotificationChannel,
} from "@ethan/shared/lib/agenda";

export async function fetchAgenda(): Promise<AgendaData> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function createAgendaEvent(item: AgendaPayload): Promise<AgendaEvent> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(item),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
  return res.json().then(d => d.event);
}

export async function updateAgendaEvent(id: string, patch: AgendaPatch): Promise<AgendaEvent> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
  return res.json().then(d => d.event);
}

export async function completeAgendaEvent(id: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda/${encodeURIComponent(id)}/complete`, { method: "POST", headers: headers() });
  if (!res.ok) throw new Error("Failed");
}

export async function deleteAgendaEvent(id: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda/${encodeURIComponent(id)}`, { method: "DELETE", headers: headers() });
  if (!res.ok) throw new Error("Failed");
}

export async function setAgendaEnabled(enabled: boolean): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda/enabled`, {
    method: "PUT",
    headers: headers(),
    body: JSON.stringify({ enabled }),
  });
  if (!res.ok) throw new Error("Failed");
}

/** All batch/tag mutations surface the backend's validation detail. */
async function agendaMutation(path: string, method: string, payload?: unknown): Promise<Response> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda${path}`, {
    method, headers: headers(),
    ...(payload !== undefined ? { body: JSON.stringify(payload) } : {}),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail ?? `Failed (${res.status})`));
  }
  return res;
}

export async function createAgendaBatch(events: AgendaPayload[]): Promise<AgendaBatchResult> {
  return (await agendaMutation("/batch", "POST", { events })).json();
}

export async function addAgendaBatchTags(event_ids: string[], tags: string[]): Promise<AgendaBatchResult> {
  return (await agendaMutation("/batch", "PATCH", { event_ids, tags })).json();
}

export async function fetchAgendaTags(): Promise<string[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/agenda/tags`, { headers: headers() });
  if (!res.ok) throw new Error(`Failed (${res.status})`);
  return res.json().then(data => data.tags);
}

export async function renameAgendaTag(tag: string, new_tag: string): Promise<void> {
  await agendaMutation("/tags", "PATCH", { tag, new_tag });
}

export async function deleteAgendaTag(tag: string): Promise<void> {
  await agendaMutation(`/tags/${encodeURIComponent(tag)}`, "DELETE");
}

export async function setAgendaPreferences(notification_channels: AgendaNotificationChannel[]): Promise<void> {
  await agendaMutation("/preferences", "PUT", { notification_channels });
}

// ── Timeline ──────────────────────────────────────────────────────

export interface TimelineTask {
  job_id: string;
  kind: "once" | "recurring";
  fire_at: string | null;
  cron: string | null;
  active_from: string | null;
  active_until: string | null;
  message: string;
  source_phase: string;
  passed: boolean | null;
}

export interface TimelineStatus {
  id: string;
  name: string;
  scene: string;
  anchor_date: string;
  current_phase: string | null;
  phase_start: string | null;
  phase_end: string | null;
  next_phase: string | null;
  next_anchor: string;
  tasks: TimelineTask[];
}

export async function fetchTimelineStatus(): Promise<TimelineStatus[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/timeline-status`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(d => d.timelines);
}

export async function syncTimelines(): Promise<{ ok: boolean; added: number; removed: number; updated: number; kept: number }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/sync-timelines`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function timelineLifecycle(timelineId: string, action: "skip_phase" | "advance_phase" | "pause" | "resume" | "cleanup"): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${getApiUrl()}/schedule/timeline/${encodeURIComponent(timelineId)}/${action}`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

// ── Background Tasks ──────────────────────────────────────────────

export interface BackgroundTask {
  id: string;
  title: string;
  status: "running" | "done" | "error" | "stopped";
  channel: string;
  started_at: number;
  elapsed_seconds: number;
  last_note?: string;
}

export async function fetchBackgroundTasks(): Promise<BackgroundTask[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/background-tasks`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(data => data.tasks);
}

export async function stopBackgroundTask(taskId: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/background-tasks/${encodeURIComponent(taskId)}/stop`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed");
}

// ── Knowledge ─────────────────────────────────────────────────────

export interface KnowledgeItem {
  source: string;
  title: string;
  content?: string;
  tags?: string[];
  doc_id?: string;
  ref?: string;
  score?: number | null;
  chunk_refs?: string[];
  truncated?: boolean;
}

export type KnowledgeSearchMode = "keyword" | "hybrid";

export interface KnowledgeIndexStatus {
  state: "ready" | "refreshing" | "building" | "failed";
  may_be_stale: boolean;
  error: string;
}

export interface KnowledgeSearchResponse {
  results: KnowledgeItem[];
  /** Older servers and remote knowledge providers may omit local index status. */
  index_status?: KnowledgeIndexStatus;
}

/** Keep the original array API for existing consumers. */
export async function searchKnowledge(q: string, limit = 10, mode: KnowledgeSearchMode = "hybrid"): Promise<KnowledgeItem[]> {
  return (await searchKnowledgeWithStatus(q, limit, mode)).results;
}

export async function searchKnowledgeWithStatus(q: string, limit = 10, mode: KnowledgeSearchMode = "hybrid"): Promise<KnowledgeSearchResponse> {
  const params = new URLSearchParams({ q, limit: String(Math.min(10, Math.max(1, Math.trunc(limit) || 10))), mode });
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/search?${params}`, { headers: headers() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
  return res.json();
}

/** source 可以是原始路径、远端 URL 或不透明 ref；仅由 URLSearchParams 编码一次。 */
export async function readKnowledge(source: string): Promise<KnowledgeItem> {
  const params = new URLSearchParams({ source, full: "true" });
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/read?${params}`, { headers: headers() });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Failed (${res.status})`);
  }
  return res.json().then(d => d.item);
}

export async function fetchKnowledge(query?: string, mode: "keyword" | "semantic" = "keyword"): Promise<KnowledgeItem[]> {
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (query && mode !== "keyword") params.set("mode", mode);
  const url = params.toString() ? `${getApiUrl()}/knowledge?${params}` : `${getApiUrl()}/knowledge`;
  const res = await fetchWithTimeout(url, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(data => data.items);
}

export async function addKnowledge(item: { title: string; content: string; created_at?: number; tags: string[] }): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(item)
  });
  if (!res.ok) throw new Error("Failed");
}

export async function updateKnowledge(source: string, item: { title: string; content: string; tags: string[] }): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/${encodeURIComponent(source)}`, {
    method: "PUT",
    headers: headers(),
    body: JSON.stringify(item),
  });
  if (!res.ok) throw new Error("Failed");
}

export type {
  HistoryImportSession,
  HistoryImportFilter,
  HistoryImportPreviewResult,
  HistoryImportResult,
} from "@ethan/shared/lib/knowledge-import-types";
import type {
  HistoryImportFilter,
  HistoryImportPreviewResult,
  HistoryImportResult,
} from "@ethan/shared/lib/knowledge-import-types";

function knowledgeImportError(status: number, body: unknown, fallback: string): string {
  const detail = (body as { detail?: string } | null)?.detail;
  return typeof detail === "string" && detail ? detail : `${fallback} (${status})`;
}

export async function previewKnowledgeImport(filter: HistoryImportFilter, timeoutMs = 60_000): Promise<HistoryImportPreviewResult> {
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/import/preview`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(filter),
    timeoutMs,
  });
  if (!res.ok) throw new Error(knowledgeImportError(res.status, await res.json().catch(() => null), "预览失败"));
  return res.json();
}

export async function importKnowledgeHistory(filter: HistoryImportFilter, timeoutMs = 120_000): Promise<HistoryImportResult> {
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/import`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(filter),
    timeoutMs,
  });
  if (!res.ok) throw new Error(knowledgeImportError(res.status, await res.json().catch(() => null), "导入失败"));
  return res.json();
}

export async function deleteKnowledge(source: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/knowledge/${encodeURIComponent(source)}`, {
    method: "DELETE",
    headers: headers()
  });
  if (!res.ok) throw new Error("Failed");
}

// ── Poll ──────────────────────────────────────────────────────────

export interface PollData {
  sessions: Pick<SessionInfo, "id" | "title" | "model" | "updated_at" | "source" | "mode" | "pinned_at">[];
  active_sessions?: string[];
}

export async function fetchPoll(hideHeartbeat?: boolean, hideScheduled?: boolean): Promise<PollData> {
  const params = new URLSearchParams();
  if (hideHeartbeat) params.set("hide_heartbeat", "true");
  if (hideScheduled) params.set("hide_scheduled", "true");
  const qs = params.toString();
  const res = await fetchWithTimeout(`${getApiUrl()}/poll${qs ? `?${qs}` : ""}`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

// ── Logs ──────────────────────────────────────────────────────────

export async function fetchLogs(type: "backend" | "frontend" = "backend", lines: number = 500, q?: string): Promise<string> {
  const params = new URLSearchParams({ type, lines: String(lines) });
  if (q) params.set("q", q);
  const res = await fetchWithTimeout(`${getApiUrl()}/logs?${params}`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch logs");
  const data = await res.json();
  return data.content || "";
}

// ── Skills ────────────────────────────────────────────────────────

export interface SkillInfo {
  name: string;
  description: string;
  trigger: string[];
  content: string;
}

export async function fetchSkills(): Promise<SkillInfo[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skills`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch skills");
  return res.json().then(data => data.skills);
}

export async function fetchSkill(name: string): Promise<SkillInfo> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skills/${encodeURIComponent(name)}`, { headers: headers() });
  if (!res.ok) throw new Error("Skill not found");
  return res.json();
}

export async function saveSkill(skill: SkillInfo): Promise<{ name: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skills`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(skill)
  });
  if (!res.ok) throw new Error("Failed to save skill");
  return res.json();
}

export async function deleteSkill(name: string): Promise<{ ok: boolean; removed?: string[]; error?: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skills/${encodeURIComponent(name)}`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return { ok: false, error: err.detail || `Failed (${res.status})` };
  }
  return res.json();
}

// ── Skill Context ─────────────────────────────────────────────────

export interface SkillContextItem {
  name: string;
  description: string;
  trigger: string[];
  category: string;  // "default" | "discoverable" | "plugin" | "disabled"
  is_default: boolean;
  full_tokens: number;
  brief_tokens: number;
  has_references: boolean;
  reference_count: number;
}

export interface SkillContextSummary {
  default_count: number;
  discoverable_count: number;
  plugin_count: number;
  total_default_tokens: number;
  total_discoverable_tokens: number;
  total_tokens: number;
}

export interface SkillContextResult {
  skills: SkillContextItem[];
  summary: SkillContextSummary;
}

export async function fetchSkillContext(): Promise<SkillContextResult> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skill-context`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch skill context");
  return res.json();
}

export async function updateSkillCategory(skillName: string, category: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/skill-context`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ skill_name: skillName, category }),
  });
  if (!res.ok) throw new Error("Failed to update skill category");
}

// ── Onboarding ────────────────────────────────────────────────────

export interface OnboardingStatus {
  first_time: boolean;
  message: string;
}

export async function fetchOnboardingStatus(): Promise<OnboardingStatus> {
  const res = await fetchWithTimeout(`${getApiUrl()}/onboarding/status`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch onboarding status");
  return res.json();
}

export async function completeOnboarding(agent_name: string, user_info: string): Promise<{ ok: boolean; agent_name: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/onboarding/complete`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ agent_name, user_info }),
  });
  if (!res.ok) throw new Error("Failed to complete onboarding");
  const data = await res.json();
  // 完成后失效 onboarding 缓存（first_time 变 false）
  bustCache("onboarding");
  return data;
}

// ── Channels ──────────────────────────────────────────────────────

export interface ChannelInfo {
  id: string;
  name: string;
  enabled: boolean;
  config: Record<string, unknown>;
}

export async function fetchChannels(): Promise<ChannelInfo[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/channels`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(d => d.channels);
}

export async function patchChannel(channelId: string, config: Record<string, unknown>): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/channels`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ channel_id: channelId, config }),
  });
  if (!res.ok) throw new Error("Failed");
}

export interface LarkDepsStatus {
  lark_oapi_installed: boolean;
  lark_cli_installed: boolean;
  lark_cli_app_synced: boolean;
  lark_cli_app_matches: boolean;
  installing: boolean;
  last_error: string;
  last_run_at: string;
  installed_by: string;
}

export async function fetchLarkDepsStatus(): Promise<LarkDepsStatus> {
  const res = await fetchWithTimeout(`${getApiUrl()}/channels/lark/deps-status`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function installLarkDeps(): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/channels/lark/install-deps`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed");
}

// ── Docs ──────────────────────────────────────────────────────────

/** 静态文档基路径（GitHub Pages 部署时由 CI 注入）。未设置时走后端 API。 */
const STATIC_DOCS_BASE = "";

export interface DocMeta { slug: string; title: string; filename: string; }

export async function fetchDocsList(): Promise<DocMeta[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/docs`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(d => d.docs);
}

export async function fetchDoc(slug: string): Promise<{ slug: string; content: string }> {
  if (STATIC_DOCS_BASE) {
    const res = await fetchWithTimeout(`${STATIC_DOCS_BASE}/${slug}.json`);
    if (!res.ok) throw new Error("Failed");
    return res.json();
  }
  const res = await fetchWithTimeout(`${getApiUrl()}/docs/${slug}`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

/** 解析文档中的图片路径（静态模式用 STATIC_DOCS_BASE，否则用 API_URL） */
export function resolveDocsImageUrl(src: string): string {
  if (src.startsWith("./images/")) {
    const filename = src.slice("./images/".length);
    return STATIC_DOCS_BASE
      ? `${STATIC_DOCS_BASE}/images/${filename}`
      : `${getApiUrl()}/docs/images/${filename}`;
  }
  return src;
}

// ── API Keys ──────────────────────────────────────────────────────

export interface APIKeyInfo {
  id: string;
  name: string;
  key_preview: string;
  created_at: number;
  last_used_at: number | null;
}

export interface APIKeyCreated extends APIKeyInfo {
  key: string; // full key, only returned on creation
}

export async function fetchAPIKeys(): Promise<APIKeyInfo[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/api-keys`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json().then(d => d.keys);
}

export async function createAPIKey(name: string): Promise<APIKeyCreated> {
  const res = await fetchWithTimeout(`${getApiUrl()}/api-keys`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function deleteAPIKey(keyId: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/api-keys/${keyId}`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed");
}
