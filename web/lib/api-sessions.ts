/** Session 相关类型和 API。 */

import { API_URL, fetchWithTimeout, getAuthToken, headers, LLM_TASK_TIMEOUT_MS } from "./api-base";
import { readSessionDetail, writeSessionDetail, deleteSessionDetail, readSessionList, writeSessionList, makeListKey, isOffline } from "./session-db";

export interface SessionInfo {
  id: string;
  title: string;
  model: string;
  created_at: number;
  updated_at: number;
  snippet?: string;
  source?: string;
  is_scheduled?: boolean;
  mode?: string;
  pinned_at?: number;
  last_read_at?: number;
  /** 归档会话标识：来自归档库时非空，值为归档文件名 */
  is_archived?: boolean;
  archive_file?: string | null;
}

/** 分类只依赖来源、服务端标记或旧版保留前缀，不猜测标题语义。 */
export function isScheduledSession(session: { title?: string; source?: string; is_scheduled?: boolean }): boolean {
  return session.source === "schedule" || session.is_scheduled === true || !!session.title?.startsWith("[定时]");
}

/** 仅剥离实际存在的旧版前缀，保留无前缀/已重命名标题。 */
export function scheduledSessionTitle(title: string): string {
  return title.startsWith("[定时]") ? title.slice("[定时]".length).trimStart() : title;
}

export interface SessionDetail {
  id: string;
  title: string;
  model: string;
  source?: string;
  is_scheduled?: boolean;
  mode?: string;
  pinned_at?: number;
  active_run?: boolean;
  pending_injected?: Array<{ id: string; content: string }>;
  /** 外部内核自己的会话 id（DSH 的 session-xxx / Claude 的 UUID）。原生内核为空。 */
  kernel_session_id?: string;
  /** 产生上面那个 id 的内核名（dsh / claude_code / pi …） */
  kernel_kind?: string;
  is_archived?: boolean;
  archive_file?: string | null;
  messages: {
    role: string;
    content: string;
    id?: number;
    created_at?: number;
    quote?: { role: "user" | "assistant"; content: string } | null;
    usage?: { input: number; output: number; cache: number };
    intermediate_blob_id?: number;
    a2ui?: unknown[];
    mcp_apps?: Array<{ uri: string; data?: Record<string, unknown>; html?: string; csp?: Record<string, string[]> }>;
    images?: Array<{ data?: string; media_type?: string; dataUrl?: string }>;
    matched_skills?: Array<{ name: string; is_default?: boolean }>;
    ttfb_ms?: number;
    total_ms?: number;
    tool_steps?: Array<{
      tool: string;
      args: string;
      intent?: string;
      state: string;
      duration_ms?: number | null;
      gen_ms?: number | null;
      result_preview?: string;
      progress_call_id?: string;
      public_progress?: string;
      result_detail?: string;
      thought?: string;
      entity_type?: string;
      entity_id?: string;
      injected?: string[];
      sub_steps?: Array<{
        tool: string;
        args: string;
        state: string;
        duration_ms?: number | null;
        result_preview?: string;
      }>;
    }>;
  }[];
}

export async function fetchSessions(limit = 50, offset = 0, q?: string, source?: string, mode?: string, hideHeartbeat?: boolean, hideScheduled?: boolean, titlePrefixes?: string, hasImages?: boolean, hideBackground?: boolean, category?: string): Promise<SessionInfo[]> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (q) params.set("q", q);
  if (source) params.set("source", source);
  if (mode !== undefined) params.set("mode", mode);
  if (hideHeartbeat) params.set("hide_heartbeat", "true");
  if (hideScheduled) params.set("hide_scheduled", "true");
  if (hideBackground) params.set("hide_background", "true");
  if (titlePrefixes) params.set("title_prefixes", titlePrefixes);
  if (hasImages) params.set("has_images", "true");
  if (category) params.set("category", category);

  // 离线时直接返回缓存
  if (isOffline()) {
    const cacheKey = makeListKey({ limit, offset, q, source, mode, hideHeartbeat, hideScheduled, hideBackground, titlePrefixes, hasImages }) + (category ? `|category=${encodeURIComponent(category)}` : "");
    const cached = await readSessionList(cacheKey);
    if (cached) return cached;
    throw new Error("离线模式：无可用缓存");
  }

  const res = await fetchWithTimeout(`${API_URL}/sessions?${params}`, { headers: headers() });
  if (!res.ok) {
    // 网络失败时降级到缓存，与 fetchSession 行为一致
    const cacheKey = makeListKey({ limit, offset, q, source, mode, hideHeartbeat, hideScheduled, hideBackground, titlePrefixes, hasImages }) + (category ? `|category=${encodeURIComponent(category)}` : "");
    const cached = await readSessionList(cacheKey);
    if (cached) return cached;
    throw new Error("Failed to fetch sessions");
  }
  const data = await res.json();
  const sessions = data.sessions as SessionInfo[];
  (sessions as SessionInfo[] & { total?: number }).total = data.total ?? undefined;
  // 写入缓存（fire-and-forget，不阻塞返回）
  const cacheKey = makeListKey({ limit, offset, q, source, mode, hideHeartbeat, hideScheduled, hideBackground, titlePrefixes, hasImages }) + (category ? `|category=${encodeURIComponent(category)}` : "");
  writeSessionList(cacheKey, sessions).catch(() => {});
  return sessions;
}

/** 标记会话已读：未读水位推进到 updated_at（消除红点）。返回是否有实际推进。 */
export async function markSessionRead(id: string): Promise<boolean> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/read`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to mark session read");
  const data = await res.json();
  return !!data.advanced;
}

export async function renameSession(id: string, title: string): Promise<void> {
  await fetchWithTimeout(`${API_URL}/sessions/${id}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ title }),
  });
}

export async function regenSessionTitle(id: string): Promise<string | null> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/regen-title`, {
    method: "POST",
    headers: headers(),
    timeoutMs: LLM_TASK_TIMEOUT_MS,
  });
  if (!res.ok) return null;
  const data = await res.json();
  return data.ok ? data.title : null;
}

export async function updateSessionMode(id: string, mode: string): Promise<void> {
  await fetchWithTimeout(`${API_URL}/sessions/${id}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ mode }),
  });
}

/** 将会话绑定的模型写回后端，用于「点击重名候选 → 持久化到当前会话」场景。
 *  PATCH /sessions/{id} 接受 { model }，与 updateSessionMode 复用同一端点。 */
export async function updateSessionModel(id: string, model: string): Promise<void> {
  await fetchWithTimeout(`${API_URL}/sessions/${id}`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ model }),
  });
}

export async function pinSession(id: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/pin`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to pin session");
}

export async function unpinSession(id: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/pin`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to unpin session");
}

export async function fetchPinnedSessions(): Promise<SessionInfo[]> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/pinned`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch pinned sessions");
  const data = await res.json();
  return data.sessions as SessionInfo[];
}

export async function createSession(model?: string, mode?: string, source?: string): Promise<{ id: string; title: string; model: string; mode?: string; source?: string }> {
  const params = new URLSearchParams();
  if (model) params.append("model", model);
  if (mode) params.append("mode", mode);
  // source 用于标记会话来源，桌面端传 "desktop"，Web 端留空由后端判定为 web。
  if (source) params.append("source", source);
  const qs = params.toString();
  const res = await fetchWithTimeout(`${API_URL}/sessions${qs ? `?${qs}` : ""}`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to create session");
  return res.json();
}

/**
 * 按页拉取会话消息（分页版 fetchSession）。
 *
 * - `limit`：最多取多少条（不传 = 全量，等价于旧行为）
 * - `before`：只取 id 小于它的消息，用于「上滚加载更早一页」
 *
 * 返回体比 SessionDetail 多了 `has_more` / `oldest_id`：前端据此决定还能不能继续上滚、
 * 以及下次把哪个 id 当 before 传回来。
 *
 * 注意：分页结果**不写入离线缓存**。缓存的是「整个会话」的语义，只存一页会让
 * 离线时看到残缺历史。离线场景仍走 fetchSession 的全量 / 缓存路径。
 */
export async function fetchSessionPage(
  id: string,
  opts: { limit?: number; before?: number } = {},
): Promise<SessionDetail & { has_more?: boolean; oldest_id?: number | null }> {
  const params = new URLSearchParams();
  if (opts.limit != null) params.set("limit", String(opts.limit));
  if (opts.before != null) params.set("before", String(opts.before));
  const qs = params.toString();
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}${qs ? `?${qs}` : ""}`, { headers: headers() });
  if (!res.ok) throw new Error("Session not found");
  return res.json();
}

export async function fetchSession(id: string): Promise<SessionDetail> {
  // 离线时先返回缓存
  if (isOffline()) {
    const cached = await readSessionDetail(id);
    if (cached) return cached;
    throw new Error("离线模式：无可用缓存");
  }

  let res: Response;
  try {
    res = await fetchWithTimeout(`${API_URL}/sessions/${id}`, { headers: headers() });
  } catch {
    // 网络错误（fetch 抛错）才降级到缓存
    const cached = await readSessionDetail(id);
    if (cached) return cached;
    throw new Error("Session not found");
  }
  // 4xx 客户端错误（如 404 会话已删除）：直接抛错，不降级缓存，避免已删会话"诈尸"
  if (res.status >= 400 && res.status < 500) {
    throw new Error("Session not found");
  }
  if (!res.ok) {
    // 5xx 服务端错误：降级到缓存
    const cached = await readSessionDetail(id);
    if (cached) return cached;
    throw new Error("Session not found");
  }
  const detail = await res.json();
  writeSessionDetail(id, detail).catch(() => {});
  return detail;
}

export async function deleteSession(id: string): Promise<void> {
  await fetchWithTimeout(`${API_URL}/sessions/${id}`, { method: "DELETE", headers: headers() });
  // 清除 IndexedDB 缓存，避免离线时已删会话仍可读出导致"诈尸"
  deleteSessionDetail(id).catch(() => {});
}

/** 批量删除会话。返回 (deleted, missing)：missing 是「列表已过期、服务端已不存在」的数量。 */
export async function deleteSessionsBatch(
  ids: string[]
): Promise<{ deleted: number; missing: number }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/delete-batch`, {
    method: "POST",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ ids }),
  });
  if (!res.ok) throw new Error("Batch delete failed");
  const data = await res.json();
  // 清掉这些会话的 IndexedDB 缓存（不管服务端是否真的删了，本地都该失效）
  ids.forEach((id) => deleteSessionDetail(id).catch(() => {}));
  return { deleted: data.deleted ?? 0, missing: data.missing ?? 0 };
}

/** 批量标记/取消「完成」（标题 ✅ 前缀约定）。 */
export async function toggleDoneSessionsBatch(
  ids: string[],
  done: boolean
): Promise<{ updated: number; missing: number; skipped: number }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/toggle-done-batch`, {
    method: "POST",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ ids, done }),
  });
  if (!res.ok) throw new Error("Batch toggle done failed");
  const data = await res.json();
  return { updated: data.updated ?? 0, missing: data.missing ?? 0, skipped: data.skipped ?? 0 };
}

export async function deleteMessage(sessionId: string, messageId: number): Promise<void> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${sessionId}/messages/${messageId}`, { method: "DELETE", headers: headers() });
  if (!res.ok) throw new Error("Delete message failed");
}

/** 编辑消息正文（阅读模式编辑）。后续对话上下文使用编辑后的版本。 */
export async function updateMessage(sessionId: string, messageId: number, content: string): Promise<void> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${sessionId}/messages/${messageId}`, {
    method: "PATCH",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
  if (!res.ok) throw new Error("Update message failed");
}

export async function fetchMessageIntermediate(sessionId: string, messageId: number): Promise<string> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${sessionId}/messages/${messageId}/intermediate`, { headers: headers() });
  if (!res.ok) {
    let detail = "过程记录加载失败";
    try {
      const body = await res.clone().json();
      detail = typeof body?.detail === "string" ? body.detail : detail;
    } catch {}
    throw new Error(detail);
  }
  return res.text();
}

export async function compactSession(id: string): Promise<{ ok: boolean; summary: string }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/compact`, {
    method: "POST",
    headers: headers(),
    timeoutMs: LLM_TASK_TIMEOUT_MS,
  });
  if (!res.ok) throw new Error("Compact failed");
  return res.json();
}

// 生成当前会话的总结（只读，不修改历史）
export async function summarySession(id: string): Promise<{ ok: boolean; summary: string }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/${id}/summary`, {
    method: "POST",
    headers: headers(),
    timeoutMs: LLM_TASK_TIMEOUT_MS,
  });
  if (!res.ok) throw new Error("Summary failed");
  return res.json();
}

export async function cleanupTrivialSessions(): Promise<{ deleted: number; deleted_ids: string[] }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/cleanup-trivial`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Cleanup failed");
  return res.json();
}

/** 上传聊天附件（非图片）。session_id 有则直接落到 uploads/<session_id>/，否则落 uploads/_pending/ 等落库时归位。 */
export async function uploadFile(
  file: File,
  sessionId?: string | null,
): Promise<{ path: string; filename: string; size?: number; rel_path?: string }> {
  const form = new FormData();
  form.append("file", file);
  const h: HeadersInit = {};
  const token = getAuthToken();
  if (token) h["Authorization"] = `Bearer ${token}`;
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const res = await fetchWithTimeout(`${API_URL}/upload${q}`, { method: "POST", headers: h, body: form });
  if (!res.ok) {
    // 413 是「文件过大」，把后端原因透出来，别一律吞成 Upload failed
    let detail = "";
    try {
      detail = (await res.json())?.detail || "";
    } catch {}
    throw new Error(detail || `Upload failed (${res.status})`);
  }
  return res.json();
}

export async function fetchToolRaw(
  sessionId: string,
  messageId: number,
  index: number,
  field: "args" | "result" | "both" = "args",
  toolCallId?: string,
): Promise<{ args?: string; result?: string }> {
  const params = new URLSearchParams({ index: String(index), field });
  if (toolCallId) params.set("tool_call_id", toolCallId);
  const res = await fetchWithTimeout(`${API_URL}/sessions/${sessionId}/messages/${messageId}/tool-raw?${params}`, {
    headers: headers(),
  });
  if (!res.ok) throw new Error(`Failed to fetch tool raw: ${res.status}`);
  return res.json();
}

// ── 会话归档（设置 → 数据管理）──────────────────────────────────────────

export interface ArchivePreview {
  days: number;
  cutoff_ts: number;
  cutoff_date: string;
  session_count: number;
  message_count: number;
  oldest_date: string | null;
  newest_date: string | null;
}

export interface ArchiveEntry {
  file: string;
  start_date: string;
  end_date: string;
  size_bytes: number;
  created_at: number;
}

export interface ArchiveRunResult {
  archived_sessions: number;
  archived_messages: number;
  removed_sessions?: number;
  archive_file: string | null;
  start_date: string | null;
  end_date: string | null;
  size_bytes: number;
}

/** 预览：归档 N 天前的会话会命中多少（不执行）。 */
export async function previewArchive(days: number): Promise<ArchivePreview> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/archive/preview?days=${days}`, { headers: headers() });
  if (!res.ok) throw new Error("Archive preview failed");
  return res.json();
}

/** 执行归档：备份 N 天前的未置顶会话到 archive/ 并从主库移除。大库可能耗时较长。 */
export async function runArchive(days: number): Promise<ArchiveRunResult> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/archive/run`, {
    method: "POST",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ days }),
    timeoutMs: LLM_TASK_TIMEOUT_MS,
  });
  if (!res.ok) throw new Error("Archive run failed");
  return res.json();
}

/** 列出已有归档备份（文件名含时间范围）。 */
export async function listArchives(): Promise<{ archives: ArchiveEntry[] }> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/archives`, { headers: headers() });
  if (!res.ok) throw new Error("List archives failed");
  return res.json();
}

// ── 归档会话浏览与跨库搜索 ────────────────────────────────────────────────

export interface ArchiveSessionListResult {
  sessions: SessionInfo[];
  total: number;
  file: string;
}

/** 分页浏览某个归档库里的会话（只读，不恢复）。 */
export async function fetchArchiveSessions(file: string, limit = 21, offset = 0, q?: string, source?: string, mode?: string, hideHeartbeat?: boolean, hideScheduled?: boolean, titlePrefixes?: string, hasImages?: boolean, hideBackground?: boolean, category?: string): Promise<ArchiveSessionListResult> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (q) params.set("q", q);
  if (source) params.set("source", source);
  if (mode !== undefined) params.set("mode", mode);
  if (hideHeartbeat) params.set("hide_heartbeat", "true");
  if (hideScheduled) params.set("hide_scheduled", "true");
  if (hideBackground) params.set("hide_background", "true");
  if (titlePrefixes) params.set("title_prefixes", titlePrefixes);
  if (hasImages) params.set("has_images", "true");
  if (category) params.set("category", category);
  const res = await fetchWithTimeout(`${API_URL}/sessions/archives/${encodeURIComponent(file)}/sessions?${params}`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch archive sessions");
  const data = await res.json();
  const sessions = (data.sessions || []) as SessionInfo[];
  sessions.forEach((s) => { s.is_archived = true; s.archive_file = file; });
  return { sessions, total: data.total ?? sessions.length, file: data.file ?? file };
}

/** 归档会话详情（只读预览，不会恢复进主库）。 */
export async function fetchArchiveSession(file: string, sessionId: string): Promise<SessionDetail> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/archives/${encodeURIComponent(file)}/sessions/${sessionId}`, { headers: headers() });
  if (!res.ok) throw new Error("Archive session not found");
  return res.json();
}

/** 跨库搜索：主库 + 全部归档库合并（主库优先去重，updated_at DESC）。 */
export async function searchAllSessions(q: string, limit = 50, offset = 0, source?: string, mode?: string, hideHeartbeat?: boolean, hideScheduled?: boolean, titlePrefixes?: string, hasImages?: boolean, hideBackground?: boolean, category?: string): Promise<ArchiveSessionListResult> {
  const params = new URLSearchParams({ q, limit: String(limit), offset: String(offset) });
  if (source) params.set("source", source);
  if (mode !== undefined) params.set("mode", mode);
  if (hideHeartbeat) params.set("hide_heartbeat", "true");
  if (hideScheduled) params.set("hide_scheduled", "true");
  if (hideBackground) params.set("hide_background", "true");
  if (titlePrefixes) params.set("title_prefixes", titlePrefixes);
  if (hasImages) params.set("has_images", "true");
  if (category) params.set("category", category);
  const res = await fetchWithTimeout(`${API_URL}/sessions/search?${params}`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to search sessions");
  const data = await res.json();
  const sessions = (data.sessions || []) as SessionInfo[];
  return { sessions, total: data.total ?? sessions.length, file: "" };
}

/** 归档消息的过程记录（只读）。 */
export async function fetchArchiveMessageIntermediate(file: string, sessionId: string, messageId: number): Promise<string> {
  const res = await fetchWithTimeout(`${API_URL}/sessions/archives/${encodeURIComponent(file)}/sessions/${sessionId}/messages/${messageId}/intermediate`, { headers: headers() });
  if (!res.ok) {
    let detail = "过程记录加载失败";
    try {
      const body = await res.clone().json();
      detail = typeof body?.detail === "string" ? body.detail : detail;
    } catch {}
    throw new Error(detail);
  }
  return res.text();
}

/** 归档消息的工具调用原始参数/结果（只读）。 */
export async function fetchArchiveToolRaw(file: string, sessionId: string, messageId: number, index: number, field: "args" | "result" | "both" = "args", toolCallId?: string): Promise<{ args?: string; result?: string }> {
  const params = new URLSearchParams({ index: String(index), field });
  if (toolCallId) params.set("tool_call_id", toolCallId);
  const res = await fetchWithTimeout(`${API_URL}/sessions/archives/${encodeURIComponent(file)}/sessions/${sessionId}/messages/${messageId}/tool-raw?${params}`, { headers: headers() });
  if (!res.ok) throw new Error(`Failed to fetch archive tool raw: ${res.status}`);
  return res.json();
}
