/** Chat streaming 相关类型和 API。 */

import { fetchWithTimeout, getApiUrl, headers } from "./api-base";
import { activeSupplementIdentity, bindSupplementStream, getSupplementScope, hasSupplementBinding } from "@ethan/shared/chat/supplement-scope";
import { supplementImagePath, type PendingSupplement, type SupplementImagePayload } from "@ethan/shared/chat/supplement-images";
import { SupplementHttpError } from "@ethan/shared/chat/supplement-error";
import type { RecoveryRun } from "@ethan/shared/chat/use-run-recovery";
export type { RecoveryRun, RecoveryStatus } from "@ethan/shared/chat/use-run-recovery";

export async function fetchRecoveryRuns(signal?: AbortSignal): Promise<{ runs: RecoveryRun[] }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/runs/recovery?ui=1`, { headers: headers(), signal });
  if (!res.ok) throw new Error(await friendlyHttpError(res));
  return res.json();
}

export async function dismissRecoveryRun(messageId: number): Promise<{ run: RecoveryRun }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/runs/recovery/${encodeURIComponent(messageId)}/dismiss`, {
    method: "POST", headers: headers(),
  });
  if (!res.ok) throw new Error(await friendlyHttpError(res));
  return res.json();
}

export async function cancelRecoveryRun(messageId: number): Promise<{ run: RecoveryRun }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/runs/recovery/${encodeURIComponent(messageId)}/cancel`, {
    method: "POST", headers: headers(),
  });
  if (!res.ok) throw new Error(await friendlyHttpError(res));
  return res.json();
}

/** Only explicit user confirmation can resume a run requiring confirmation. */
export async function resumeRecoveryRun(messageId: number, confirmed = false): Promise<{ run: RecoveryRun }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/runs/recovery/${encodeURIComponent(messageId)}/resume`, {
    method: "POST", headers: headers(), body: JSON.stringify({ confirmed }),
  });
  if (!res.ok) throw new Error(await friendlyHttpError(res));
  return res.json();
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  created_at?: number;
  images?: { data: string; media_type: string }[];  // base64 raw (no data: prefix)
  // 非图片附件：只传元数据（含服务端路径），正文留在 uploads/ 目录
  files?: { name: string; path: string; rel_path?: string; size?: number; media_type?: string }[];
}

export type StreamChunk = { event_id?: number; run_id?: string; content?: string; done?: boolean; stopped?: boolean; incomplete?: boolean; reason_code?: string; message?: string; finish_reason?: string | null; error?: string; model?: string; usage?: Record<string, number>; ttfb_ms?: number; total_ms?: number; message_id?: number; title?: string; tool?: string; args?: string; intent?: string; state?: string; id?: string; duration_ms?: number; gen_ms?: number | null; ended_at?: number | null; result_preview?: string; result_detail?: string; progress_call_id?: string; public_progress?: string; entity_type?: string; entity_id?: string; injected?: string[]; injected_added?: PendingSupplement; injected_ids?: string[]; supplement_images?: string | null; injected_removed?: string; sub_steps?: Array<{ tool: string; args: string; state: string; duration_ms?: number | null; result_preview?: string }>; ui?: unknown[]; mcp_app?: { uri: string; data?: Record<string, unknown>; html?: string; csp?: Record<string, string[]> }; cards?: Array<{ type: string; [key: string]: unknown }>; consent_request?: boolean; request_id?: string; description?: string; detail?: string; thinking?: boolean; heartbeat?: boolean; elapsed?: number; skills_matched?: Array<{ name: string; is_default?: boolean }>; kernel?: string; kernel_name?: string; kernel_session_id?: string; kernel_kind?: string; background_polling?: boolean; bg_polling?: boolean; polling_message?: string; new_message?: boolean; tool_output?: boolean; tool_output_snapshot?: boolean; tool_output_end?: boolean; output?: string; dropped_chars?: number; confirm_browser_cleanup?: boolean; sessions?: Array<{ sessionId: string; title: string; tabCount: number }>; ask_user_request?: boolean; question?: string; options?: Array<{ label: string; value: string }>; default?: string; timeout?: number; wait_for_user_request?: boolean; prompt?: string; input_type?: string; placeholder?: string; confirm_label?: string; cancel_label?: string };

/** SSE 读空闲超时：后端 _sse_from_run 每 15s 必发一行 `: keepalive` 注释，
 *  所以正常连接最多 15s 就有字节。取 45s（3 个 keepalive 周期）作为「连接半死」
 *  判据。fetchWithTimeout 的超时只覆盖建连，管不到这里的 reader.read()；不加这层，
 *  WebKit/休眠唤醒/代理切换导致的半死连接会让 read() 永久 pending，
 *  consumeStream 末尾的 setStreaming(false) 永远不执行 —— 停止按钮僵尸、
 *  发送被 streamingRef 静默拦截（2026-12-21 fe61 会话 23 分钟僵尸态事故，
 *  发生在桌面端 v1.0.15/WebKit）。 */
const SSE_READ_IDLE_TIMEOUT_MS = 45_000;

/** 带空闲超时的 reader.read()：超时后取消底层流并抛错，错误消息含
 *  "SSE connection dropped"，复用 use-chat-stream 已有的断线重连/定稿链。 */
async function readSSEChunk(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  idleTimeoutMs: number,
): Promise<ReadableStreamReadResult<Uint8Array>> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const idle = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      reject(new Error("SSE connection dropped: read idle timeout"));
      void reader.cancel().catch(() => {});
    }, idleTimeoutMs);
  });
  try {
    return await Promise.race([reader.read(), idle]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/** 把一个 SSE Response body 解析成事件流（streamChat / streamResume 共用）。
 *  SSE 的 `id:` 行是恢复游标的权威来源，覆盖 JSON 数据里的同名字段。
 *  如果连接被静默断开（未收到 done 事件就 EOF），或长时间无任何字节（半死连接），
 *  抛错让调用方触发重连。 */
const currentIdentity = () => activeSupplementIdentity(getApiUrl(), headers());
export const isCurrentSupplementStream = (sessionId: string, signal?: AbortSignal) =>
  !hasSupplementBinding(signal) || !!getSupplementScope(signal, sessionId, currentIdentity());
export const hasCurrentSupplementStream = (sessionId: string, signal?: AbortSignal) =>
  !!getSupplementScope(signal, sessionId, currentIdentity());

function requireBoundStream(sessionId: string, signal?: AbortSignal) {
  const identity = currentIdentity();
  const scope = signal && bindSupplementStream(signal, sessionId, identity);
  if (signal && hasSupplementBinding(signal) && !scope) {
    throw new DOMException("Stream identity changed", "AbortError");
  }
  return scope;
}

export async function* parseSSE(
  res: Response,
  idleTimeoutMs: number = SSE_READ_IDLE_TIMEOUT_MS,
): AsyncGenerator<StreamChunk> {
  const reader = res.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  let buffer = "";
  let sawDone = false;
  let eventId: number | undefined;

  while (true) {
    const { done, value } = await readSSEChunk(reader, idleTimeoutMs);
    if (done) {
      // 连接关闭：如果没收到过 done 事件，说明是被静默断开（如 WebKit 空闲超时）
      if (!sawDone) throw new Error("SSE connection dropped");
      break;
    }

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";

    for (const rawLine of lines) {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line.startsWith("id:")) {
        const parsed = Number(line.slice(3).trim());
        if (Number.isSafeInteger(parsed) && parsed >= 0) eventId = parsed;
        continue;
      }
      if (line.startsWith("data:")) {
        try {
          const chunk = JSON.parse(line.slice(5).trim());
          // SSE id 行优先；没有 id 行时只认独立游标字段，绝不回退到工具 id。
          if (eventId !== undefined) chunk.event_id = eventId;
          else if (!Number.isSafeInteger(chunk.event_id) || chunk.event_id < 0) delete chunk.event_id;
          if (chunk.done) sawDone = true;
          yield chunk;
        } catch {}
        // 一条 data 事件消费完后重置 id，下一条事件必须重新声明。
        eventId = undefined;
      }
      // SSE 注释行（如 ": keepalive"）忽略即可，不需要处理
    }
  }
}

/** 从一条中断的消息继续执行：后端读取过程记录并构造续接 prompt，走正常 chat 流程。 */
export async function* resumeFromMessage(
  sessionId: string,
  messageId: number,
  model?: string,
  signal?: AbortSignal,
  autoConsent = false,
): AsyncGenerator<StreamChunk> {
  let res: Response;
  if (sessionId) requireBoundStream(sessionId, signal);
  // 沿用当前窗口选中的模型，避免 resume 回退到默认模型；
  // auto_consent 让手动续跑沿用当前「超级权限」开关（仅本机生效，后端复核来源）。
  const params = new URLSearchParams();
  if (model) params.set("model", model);
  if (autoConsent) params.set("auto_consent", "true");
  const qs = params.toString();
  const query = qs ? `?${qs}` : "";
  try {
    res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/resume/${encodeURIComponent(messageId)}${query}`, {
      method: "POST",
      headers: headers(),
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new Error("连接不上 Ethan 服务，请确认后端已启动后重试。");
  }
  if (!res.ok) {
    throw new Error(await friendlyHttpError(res));
  }
  yield* parseSSE(res);
}

export async function* streamChat(
  messages: ChatMessage[],
  model?: string,
  sessionId?: string,
  options?: {
    quote?: { role: "user" | "assistant"; content: string } | null;
    mode?: string;
    btw?: boolean;
    review?: boolean;
    autoConsent?: boolean;
    signal?: AbortSignal;
  },
): AsyncGenerator<StreamChunk> {
  const { quote = null, mode = "", btw = false, review = false, autoConsent = false, signal } = options ?? {};
  let res: Response;
  if (sessionId) requireBoundStream(sessionId, signal);
  try {
    res = await fetchWithTimeout(`${getApiUrl()}/chat`, {
      method: "POST",
      headers: headers(),
      signal,
      body: JSON.stringify({ messages, model, stream: true, session_id: sessionId, quote: quote ?? undefined, mode: mode || undefined, btw: btw || undefined, auto_consent: autoConsent || review || undefined }),
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    // fetch 直接抛错 = 连不上后端（服务没起 / 端口不通）
    throw new Error("连接不上 Ethan 服务，请确认后端已启动（ethan serve）后重试。");
  }

  if (!res.ok) {
    throw new Error(await friendlyHttpError(res));
  }

  yield* parseSSE(res);
}

/** 把非 2xx 响应转成给用户看的中文提示。优先读后端返回的 detail，再按状态码兜底。 */
async function friendlyHttpError(res: Response): Promise<string> {
  let detail = "";
  try {
    const body = await res.clone().json();
    detail = typeof body?.detail === "string" ? body.detail : "";
  } catch {
    // 非 JSON 响应，忽略
  }
  if (detail) return detail;
  if (res.status === 401) return "登录已失效或未授权，请重新登录后重试。";
  if (res.status === 404) return "接口不存在，可能是前后端版本不匹配，建议重启服务。";
  if (res.status >= 500) return `Ethan 服务内部错误（${res.status}）。请稍后重试，或查看服务端日志 ~/.ethan/logs/api.err.log 排查。`;
  return `请求失败（${res.status}）。`;
}

/** 重连一个仍在进行的生成：刷新页面后调此函数，回放缓冲 + 继续实时。
 *  无活跃 run 时后端返回 204，这里返回 null，调用方走普通 fetchSession。
 *
 *  传输层失败（连不上 / 超时 / 连接被掐）不能静默吞成 `null`：`null` 的语义是
 *  「**后端明确说没有活跃 run**」，调用方据此走「拉最终结果」的收尾分支。把网络
 *  错误也归成 `null`，调用方就会在半途既走收尾分支、又继续等一条其实没接上的流 ——
 *  两者交错替换消息列表，是「同一条回复出现两个气泡」的来源之一（服务端仍有活跃
 *  run 时尤其明显：DB 里那条还是空的进度行）。这里按 `streamChat` 的口径抛中文错误，
 *  让调用方走自己的失败分支，而不是伪装成「没有 run」。
 *  lastEventId 非空时只回放该游标之后的事件，供同流断线重连避免重复追加正文。 */
export async function streamResume(
  sessionId: string,
  signal?: AbortSignal,
  lastEventId?: number,
  runId?: string,
): Promise<AsyncGenerator<StreamChunk> | null> {
  let res: Response;
  if (sessionId) requireBoundStream(sessionId, signal);
  const requestHeaders = new Headers(headers());
  if (lastEventId !== undefined) {
    requestHeaders.set("Last-Event-ID", String(lastEventId));
  }
  const runQuery = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  try {
    res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/stream${runQuery}`, {
      headers: requestHeaders,
      signal,
    });
  } catch (e) {
    // 用户主动中断（切会话/新发送抢占）要原样抛 AbortError，调用方据此静默收尾
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new Error("连接不上 Ethan 服务，请确认后端已启动（ethan serve）后重试。");
  }
  if (res.status === 204) return null;
  if (!res.ok) {
    throw new Error(await friendlyHttpError(res));
  }
  return parseSSE(res);
}

/** 停止某 session 进行中的生成；已生成内容会被保存并标记 [已停止]。 */
/** 运行中切换超级权限（auto_consent）。
 *
 *  启动时的 auto_consent 只在发起那一刻写入 run 的 ConsentProvider，用户在生成
 *  过程中才点开关的话不会生效（体感是「以开始时的状态为准」）。这个接口直接改
 *  活跃 run 的 provider 实例属性，下一次工具调用即按新策略走。
 *
 *  无活跃 run 时后端返回 applied=false（不报错）——开关值本身存在客户端，
 *  下一次 /api/chat 请求体会带上 auto_consent，行为依然正确。
 *  非本地来源会被后端 403（超级权限不允许远程打开）。
 */
export async function setAutoConsent(
  sessionId: string,
  enabled: boolean,
): Promise<{ ok: boolean; enabled: boolean; applied: boolean; reason?: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/auto-consent`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ session_id: sessionId, enabled }),
  });
  if (!res.ok) return { ok: false, enabled, applied: false };
  return res.json();
}

export async function stopGeneration(sessionId: string): Promise<{ ok: boolean; stopped: boolean }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/stop`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) return { ok: false, stopped: false };
  return res.json();
}

/** 跳过「Ns 后第 x/y 次重试」的退避等待，让上游立即再试一次（不取消整轮）。 */
export async function retryNowGeneration(sessionId: string): Promise<{ ok: boolean; skipped: boolean }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/retry-now`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) return { ok: false, skipped: false };
  return res.json();
}

/** 取消单个工具调用（不影响整轮生成）。被取消的工具回灌为「用户已取消」。 */
export async function cancelToolCall(sessionId: string, toolCallId: string): Promise<{ ok: boolean; cancelled: boolean }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/tool/${encodeURIComponent(toolCallId)}/cancel`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) return { ok: false, cancelled: false };
  return res.json();
}

/** 运行中向当前 session 的 Agent 上下文「补充信息」。
 *  信息会插入到下一轮调模型前的 working 列表末尾（prompt 结尾）。
 *  无活跃 run（已结束）时后端返回 409，这里抛错由调用方提示。 */
export async function injectMessage(sessionId: string, content: string): Promise<{ ok: boolean; queued: boolean; id?: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/inject`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ content }),
  });
  if (!res.ok) throw new SupplementHttpError(res.status);
  return res.json();
}

function boundImageRequest(sessionId: string, signal?: AbortSignal) {
  const scope = getSupplementScope(signal, sessionId, currentIdentity());
  if (!scope || scope.api !== scope.configuredApi || (scope.profileApi && scope.api !== scope.profileApi) ||
      (scope.profileToken !== null && scope.authorization !== `Bearer ${scope.profileToken}`) || (scope.storedToken !== null && scope.authorization !== `Bearer ${scope.storedToken}`))
    throw new SupplementHttpError(409);
  return scope;
}

export async function injectSupplementImages(sessionId: string, runId: string, capability: string, submissionId: string, content: string, images: SupplementImagePayload[], signal?: AbortSignal): Promise<{ ok: boolean; uncertain?: boolean }> {
  const scope = boundImageRequest(sessionId, signal);
  try {
    const res = await fetchWithTimeout(`${scope.api}${supplementImagePath(sessionId, runId)}`, {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: scope.authorization,
        "X-Supplement-Capability": capability, "X-Supplement-Submission": submissionId },
      body: JSON.stringify({ content, images }), signal, redirect: "error", credentials: "omit",
    });
    if (res.status >= 500 || res.status === 429) return { ok: false, uncertain: true };
    if (!res.ok) throw new SupplementHttpError(res.status);
    const ack = await res.json();
    return ack?.ok === true && typeof ack.id === "string"
      ? { ok: true } : { ok: false, uncertain: true };
  } catch (error) {
    if (error instanceof SupplementHttpError) throw error;
    return { ok: false, uncertain: true };
  }
}

export async function fetchSupplementImage(sessionId: string, runId: string, id: string, index: number, streamSignal: AbortSignal | undefined, signal: AbortSignal): Promise<Blob> {
  const scope = boundImageRequest(sessionId, streamSignal);
  const res = await fetchWithTimeout(`${scope.api}${supplementImagePath(sessionId, runId)}/${encodeURIComponent(id)}/${index}`, {
    headers: { Authorization: scope.authorization }, signal, redirect: "error", credentials: "omit",
  });
  if (!res.ok) throw new Error("补充图片不可用");
  const blob = await res.blob();
  boundImageRequest(sessionId, streamSignal);
  return blob;
}

export async function deleteSupplementImages(sessionId: string, runId: string, id: string, signal?: AbortSignal) {
  const scope = boundImageRequest(sessionId, signal);
  const res = await fetchWithTimeout(`${scope.api}${supplementImagePath(sessionId, runId)}/${encodeURIComponent(id)}`, {
    method: "DELETE", headers: { Authorization: scope.authorization }, signal, redirect: "error", credentials: "omit",
  });
  if (!res.ok) throw new SupplementHttpError(res.status);
}

/** 删除一条尚未被消费的「补充信息」（待处理区点 ×）。
 *  已消费的不受影响（仍在工具时间线的 injected 信息里）。 */
export async function deleteInjectedMessage(sessionId: string, injId: string): Promise<{ ok: boolean }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/chat/${encodeURIComponent(sessionId)}/inject/${encodeURIComponent(injId)}`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.clone().json();
      detail = typeof body?.detail === "string" ? body.detail : "";
    } catch {}
    throw new Error(detail || `删除失败（${res.status}）`);
  }
  return res.json();
}
