/** Settings 相关类型和 API（Agent/Provider/System/Profile/ToolTiers/FastRules）。 */

import { fetchWithTimeout, getApiUrl, getAuthToken, getServerUrl, headers } from "./api-base";
import { bustCache } from "./local-cache";
import type { UserIdentity } from "@ethan/shared/chat/user-identity";

// ── Agent Settings ────────────────────────────────────────────────

export interface AgentSettings {
  workspace: string;
  agent_name: string;
  language: string;
  default_model: string;
  lite_model: string;
  heartbeat_enabled: boolean;
  heartbeat_interval_minutes: number;
  heartbeat_model: string;
  schedule_model: string;
  /** true（默认）时定时/心跳任务跟随默认模型；false 时各自独立配置 */
  model_sync: boolean;
  proxy: string;
  max_tokens: number;
  max_tool_iterations: number;
}

export async function fetchAgentSettings(): Promise<AgentSettings> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/agent`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch settings");
  return res.json();
}

export async function updateAgentSettings(patch: Partial<AgentSettings>): Promise<void> {
  await fetchWithTimeout(`${getApiUrl()}/settings/agent`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch),
  });
  // 写操作成功后失效缓存，所有 useCachedResource("agentSettings") 自动 refetch
  bustCache("agentSettings");
}

// ── Provider Settings ─────────────────────────────────────────────

export type ProviderType = "anthropic" | "openai_compat";

export interface ProviderConfig {
  api_key: string;
  base_url: string | null;
  type: ProviderType;
  disable_prompt_cache: boolean;
}

export type ProviderSettings = Record<string, ProviderConfig>;

export async function fetchProviderSettings(): Promise<ProviderSettings> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/providers`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch provider settings");
  return res.json();
}

export async function updateProviderSettings(patch: ProviderSettings): Promise<void> {
  await fetchWithTimeout(`${getApiUrl()}/settings/providers`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch),
  });
}

export async function deleteProvider(key: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/providers/${encodeURIComponent(key)}`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to delete provider");
}

export async function renameProvider(oldKey: string, newKey: string): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/providers/${encodeURIComponent(oldKey)}/rename`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ new_key: newKey }),
  });
  if (!res.ok) throw new Error("Failed to rename provider");
}

// ── Provider Presets ──────────────────────────────────────────────

export interface ProviderPreset {
  key: string;
  base_url: string;
  type: ProviderType;
  disable_prompt_cache?: boolean;
  description: string;
  models: string[];
}

export async function fetchProviderPresets(): Promise<ProviderPreset[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/providers/presets`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch provider presets");
  const data = await res.json();
  return data.presets;
}

// ── System Settings ───────────────────────────────────────────────

export interface SystemSettings {
  identity: string;
  soul: string;
  agent: string;
  tools: string;
  heartbeat: string;
  naming: string;
}

export async function fetchSystemSettings(): Promise<SystemSettings> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/system`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch system settings");
  return res.json();
}

export async function updateSystemSettings(patch: Partial<SystemSettings>): Promise<void> {
  await fetchWithTimeout(`${getApiUrl()}/settings/system`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch),
  });
}

// ── User Profile (我的画像) ───────────────────────────────────────

export interface UserProfileData {
  content: string;
  display_name: string;
  /** 相对 URL（`assets/images/_profile/img_avatar.<ext>`）；未设置头像时为空串 */
  avatar_url: string;
}

export async function fetchUserProfile(): Promise<string> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/profile`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch user profile");
  return (await res.json()).content;
}

/** 与 fetchUserProfile 同源，但一并取回头像/显示名（设置页预览用）。 */
export async function fetchUserProfileData(): Promise<UserProfileData> {
  const res = await fetchWithTimeout(`${getApiUrl()}/settings/profile`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch user profile");
  const data = await res.json();
  return {
    content: data.content ?? "",
    display_name: data.display_name ?? "",
    avatar_url: data.avatar_url ?? "",
  };
}

export async function updateUserProfile(content: string): Promise<void> {
  await fetchWithTimeout(`${getApiUrl()}/settings/profile`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify({ content }),
  });
}

// ── 气泡身份（头像 / 显示名） ─────────────────────────────────────

export type { UserIdentity } from "@ethan/shared/chat/user-identity";

/** 对话气泡用的身份信息。轻量接口，聊天页挂载时读一次。 */
export async function fetchUserIdentity(): Promise<UserIdentity> {
  const res = await fetchWithTimeout(`${getApiUrl()}/user/identity`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch user identity");
  const data = await res.json();
  return {
    user_id: data.user_id ?? "",
    display_name: data.display_name ?? "",
    avatar_url: data.avatar_url ?? "",
  };
}

/** 上传头像（唯一设置头像的途径），返回新的相对 URL。 */
export async function uploadAvatar(file: File): Promise<string> {
  const form = new FormData();
  form.append("file", file);
  // 多部分请求不能手写 Content-Type —— 必须让浏览器补上带 boundary 的那个，
  // 否则后端 multipart 解析拿不到文件。
  const h: HeadersInit = {};
  const token = getAuthToken();
  if (token) h["Authorization"] = `Bearer ${token}`;
  const res = await fetchWithTimeout(`${getApiUrl()}/user/avatar`, {
    method: "PUT",
    headers: h,
    body: form,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => null);
    throw new Error(detail?.detail || "头像上传失败");
  }
  bustCache("userIdentity");
  return (await res.json()).avatar_url;
}

/** 清除头像，回到默认占位。 */
export async function clearAvatar(): Promise<void> {
  const res = await fetchWithTimeout(`${getApiUrl()}/user/avatar`, {
    method: "PATCH",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ avatar_url: "" }),
  });
  if (!res.ok) throw new Error("清除头像失败");
  bustCache("userIdentity");
}

/** 设置显示名（空串 = 清除）。名字会写进画像文档，气泡随即生效。 */
export async function updateDisplayName(displayName: string): Promise<string> {
  const res = await fetchWithTimeout(`${getApiUrl()}/user/name`, {
    method: "PATCH",
    headers: { ...headers(), "Content-Type": "application/json" },
    body: JSON.stringify({ display_name: displayName }),
  });
  if (!res.ok) throw new Error("保存名字失败");
  bustCache("userIdentity");
  return (await res.json()).display_name;
}

// ── System Prompt Preview ─────────────────────────────────────────

export interface ToolSchema {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  fast_path: boolean;
}

export interface SystemPromptPreview {
  system_prompt: string;
  tools: ToolSchema[];
  approx_tokens: number;
  approx_tools_tokens: number;
  approx_tools_chars: number;
  tool_count: number;
  approx_total_tokens: number;
  broadcast_tool_count: number;
  approx_broadcast_tools_tokens: number;
  approx_broadcast_total_tokens: number;
  chars: number;
}

export async function fetchSystemPromptPreview(): Promise<SystemPromptPreview> {
  const res = await fetchWithTimeout(`${getApiUrl()}/system-prompt-preview`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

// ── Tool Tiers ────────────────────────────────────────────────────

export interface TierTool {
  name: string;
  description: string;
  fast_path: boolean;
  in_full_base: boolean;
  side_effect: boolean;
  no_compress: boolean;
}

export interface ToolTier {
  key: "fast" | "full";
  label: string;
  desc: string;
  tools: TierTool[];
}

export interface ToolTiers {
  tiers: ToolTier[];
  fast_count: number;
  fast_rule_tool_count: number;
  full_count: number;
  longtail_count: number;
  total_count: number;
}

export async function fetchToolTiers(): Promise<ToolTiers> {
  const res = await fetchWithTimeout(`${getApiUrl()}/tool-tiers`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

// ── Fast Rules ────────────────────────────────────────────────────

export interface FastRule {
  name: string;
  keywords: string[];
  tools: string[];
  skills: string[];
}

export interface FastRules {
  fast_base_tools: string[];
  fast_rules: FastRule[];
}

export interface FastRuleOption { name: string; description: string; }
export interface FastRuleOptions {
  tools: FastRuleOption[];
  skills: FastRuleOption[];
}

export async function fetchFastRules(): Promise<FastRules> {
  const res = await fetchWithTimeout(`${getApiUrl()}/fast-rules`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function fetchFastRuleOptions(): Promise<FastRuleOptions> {
  const res = await fetchWithTimeout(`${getApiUrl()}/fast-rules/options`, { headers: headers() });
  if (!res.ok) throw new Error("Failed");
  return res.json();
}

export async function updateFastRules(patch: Partial<FastRules>): Promise<void> {
  await fetchWithTimeout(`${getApiUrl()}/fast-rules`, {
    method: "PATCH",
    headers: headers(),
    body: JSON.stringify(patch),
  });
}

// ── Plugins ─────────────────────────────────────────────────────

export interface PluginField {
  key: string;
  label: string;
  secret: boolean;
  default: string;
  hint: string;
  boolean: boolean;
}

export interface PluginInfo {
  name: string;
  label: string;
  description: string;
  category: "config" | "preset" | "builtin";
  status: "enabled" | "disabled" | "not_installed" | "always";
  fields: PluginField[];
  config_path: string;
  current_values: Record<string, string>;
  /** 启用时将安装什么的说明（pip 包/CLI/技能），用于等待期反馈。 */
  install_hint?: string;
}

export async function fetchPlugins(): Promise<PluginInfo[]> {
  const res = await fetchWithTimeout(`${getApiUrl()}/plugins`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch plugins");
  const data = await res.json();
  return data.plugins;
}

export async function addPlugin(name: string, values: Record<string, string> = {}): Promise<{ ok: boolean; message: string; restart_required: boolean; warning?: string }> {
  // 启用会同步跑 pip/CLI 安装（后端单包超时 120s，多包/慢网更久），放宽前端超时，
  // 否则前端 15s 先断、后端还在装，用户看到「失败」但实际装上了。
  const res = await fetchWithTimeout(`${getApiUrl()}/plugins/${encodeURIComponent(name)}`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ values }),
    timeoutMs: 300_000,
  });
  if (!res.ok) throw new Error("Failed to add plugin");
  return res.json();
}

export async function removePlugin(name: string): Promise<{ ok: boolean; message: string; restart_required: boolean }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/plugins/${encodeURIComponent(name)}`, {
    method: "DELETE",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to remove plugin");
  return res.json();
}

export async function restartServer(): Promise<{ ok: boolean; message: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/server/restart`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to restart server");
  return res.json();
}

// ── 幕布 MCP（OAuth 网页授权）─────────────────────────────────────
//
// 授权流程：POST start 拿授权页 URL → 系统浏览器外开（openUrl）→ 用户同意 →
// 幕布回跳后端 callback（带 code+state）→ 后端换 token 落 ~/.ethan/.secrets/。
// 前端只轮询 status。

export interface MubuMcpStatus {
  enabled: boolean;
  authorized: boolean;
  client_registered: boolean;
  tools: string[];
  server_url: string;
}

export async function fetchMubuMcpStatus(): Promise<MubuMcpStatus> {
  const res = await fetchWithTimeout(`${getApiUrl()}/mcp-oauth/mubu/status`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch mubu status");
  return res.json();
}

export async function startMubuMcpAuth(): Promise<{ ok: boolean; authorize_url: string; message: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/mcp-oauth/mubu/start`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to start mubu auth");
  return res.json();
}

export async function disconnectMubuMcp(): Promise<{ ok: boolean; message: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/mcp-oauth/mubu/disconnect`, {
    method: "POST",
    headers: headers(),
  });
  if (!res.ok) throw new Error("Failed to disconnect mubu");
  return res.json();
}

// ── 幕布统一卡片（内建接口 / 官方 MCP 三选一）─────────────────────
//
// 两条路互斥：官方 MCP 开着时内建工具不注册。写 mode 由后端原子地同时改
// tools.mubu.enabled 与 tools.mcp.servers 里的 mubu 条目。
// 授权流程仍走 /mcp-oauth/mubu/*：start 拿授权页 URL → 浏览器外开 → 幕布回跳
// 后端 callback → 前端轮询 status。

export type MubuMode = "off" | "internal" | "mcp";

export interface MubuModeStatus {
  mode: MubuMode;
  enabled: boolean;
  preferred_mode: "internal" | "mcp";
  internal_ready: boolean;
  internal_hint: string;
  mcp_authorized: boolean;
  mcp_client_registered: boolean;
  mcp_tools: string[];
  server_url: string;
}

export async function fetchMubuModeStatus(): Promise<MubuModeStatus> {
  const res = await fetchWithTimeout(`${getApiUrl()}/mubu/status`, { headers: headers() });
  if (!res.ok) throw new Error("Failed to fetch mubu mode status");
  return res.json();
}

export async function setMubuMode(
  mode: MubuMode,
  enabled?: boolean,
): Promise<{ ok: boolean; message: string; mode: string }> {
  const res = await fetchWithTimeout(`${getApiUrl()}/mubu/mode`, {
    method: "POST",
    headers: { ...headers(), "Content-Type": "application/json" },
    // enabled 省略 = 后端按 mode 决定总开关；显式传 false = 只记偏好、不打开
    body: JSON.stringify(enabled === undefined ? { mode } : { mode, enabled }),
  });
  if (!res.ok) throw new Error("Failed to set mubu mode");
  return res.json();
}

// ── 多内核（Kernel）────────────────────────────────────────────────
//
// 语义要点：**默认不安装任何外部内核依赖**。用户选中某个内核时才触发安装
// （见后端 ethan/kernel/deps.py）。所以：
//   fetchKernels()      只探测，不发安装
//   installKernel(kind) 「选中即安装」：装不上的话后端不写配置，保留原内核
//   selectKernel(kind)  切换默认内核（内部同样会确保依赖就绪）

export interface KernelCapabilities {
  streaming: boolean;
  tools: boolean;
  /** 能否执行中途向用户请求授权。外部 runtime 多为 false（权限模型不同源）。 */
  consent: boolean;
  /** 是否沿用 Ethan 的技能/记忆/系统提示词。外部 runtime 为 false。 */
  ethan_context: boolean;
  resumable: boolean;
  /** 能否共享 Ethan 的工具/技能（经 MCP 注入）——「内核作为 Ethan 心脏」的核心指标 */
  shares_ethan_tools: boolean;
  /** 不能共享时的原因（可操作说明） */
  shares_ethan_tools_reason: string;
}

export interface KernelInfo {
  kind: string;
  name: string;
  available: boolean;
  /** 不可用原因（如「未安装 claude」） */
  reason: string;
  capabilities: KernelCapabilities;
  install_command: string;
  install_hint: string;
}

export type KernelInjectContextMode = "off" | "rules_profile" | "full";

export interface KernelsResponse {
  kernels: KernelInfo[];
  default: string;
  task_rules: Record<string, string>;
  inject_context?: KernelInjectContextMode;
  last_install: {
    kind: string;
    installed: boolean;
    installing: boolean;
    last_error: string;
    last_run_at: string;
    install_command: string;
    hint: string;
  } | null;
}

function kernelEndpoint(path: string): string {
  const server = getServerUrl();
  if (!server) {
    throw new Error("未配置后端 Server 地址，请在「通用」设置中填写或检查本地 ethan 服务配置");
  }
  if (!/^https?:\/\//i.test(server)) {
    throw new Error(`后端 Server 地址格式无效（${server}），请以 http:// 或 https:// 开头`);
  }
  return `${getApiUrl()}${path}`;
}

async function parseKernelJson<T>(res: Response, endpoint: string): Promise<T> {
  const contentType = (res.headers.get("content-type") || "").toLowerCase();
  const rawText = await res.text();
  if (!rawText.trim()) {
    throw new Error(`接口返回了空响应（HTTP ${res.status}）`);
  }
  try {
    return JSON.parse(rawText) as T;
  } catch {
    // WKWebView 对 HTML/空串调用 res.json() 会直接抛 "The string did not match the expected pattern."。
    // 常见诱因：旧版后端的 SPA fallback 把未知 /api/* 回落成了 200 index.html，或 Server 地址指向了前端/代理页。
    const looksHtml = contentType.includes("text/html") || /^\s*</.test(rawText);
    if (looksHtml) {
      throw new Error(
        `接口返回了网页而非 JSON（${endpoint}），可能连接到旧版后端或前端静态页，请确认后端 ethan-agent 已升级并重启，且 Server 地址配置正确`,
      );
    }
    throw new Error(`接口响应不是有效 JSON（HTTP ${res.status}）`);
  }
}

export async function fetchKernels(): Promise<KernelsResponse> {
  const url = kernelEndpoint("/kernels");
  const res = await fetchWithTimeout(url, { headers: headers() });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body?.detail === "string" ? body.detail : body?.detail?.message || "";
    if (res.status === 404) {
      throw new Error("后端未提供 /api/kernels 接口（HTTP 404），请将后端 ethan-agent 升级并重启到最新版");
    }
    if (res.status === 401 || res.status === 403) {
      throw new Error(`后端认证失败（HTTP ${res.status}），请检查「通用」设置中的 Access Token`);
    }
    throw new Error(detail || `获取内核列表失败（HTTP ${res.status}）`);
  }
  const data = await parseKernelJson<KernelsResponse>(res, url);
  if (!data || !Array.isArray(data.kernels)) {
    throw new Error("后端返回的内核列表格式异常");
  }
  return data;
}

export interface KernelInstallResult {
  ok: boolean;
  kind: string;
  installed: boolean;
  installing?: boolean;
  last_error?: string;
  last_run_at?: string;
  install_command?: string;
  hint?: string;
  reason?: string;
}

/** 选中并安装。这是「用户选了就装，不用手敲命令」的入口。 */
export async function installKernel(kind: string): Promise<KernelInstallResult> {
  const url = kernelEndpoint("/kernels/install");
  const res = await fetchWithTimeout(url, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ kind, auto_install: true }),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw new Error(detail?.detail?.message || detail?.detail || "安装失败");
  }
  return parseKernelJson<KernelInstallResult>(res, url);
}

/** 切换默认内核。依赖装不上时后端返回 409，这里抛出带原因的错误。 */
export async function selectKernel(kind: string): Promise<{ ok: boolean; default: string }> {
  const url = kernelEndpoint("/kernels/select");
  const res = await fetchWithTimeout(url, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ kind, auto_install: true }),
    timeoutMs: 300_000,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const d = body?.detail;
    const msg = typeof d === "string" ? d : d?.message || "切换失败";
    const reason = typeof d === "object" ? d?.reason : "";
    throw new Error(reason ? `${msg}：${reason}` : msg);
  }
  const out = await parseKernelJson<{ ok: boolean; default: string }>(res, url);
  bustCache("kernels");
  return out;
}

export async function setKernelTaskRules(
  taskRules: Record<string, string>,
): Promise<{ ok: boolean; task_rules: Record<string, string> }> {
  const url = kernelEndpoint("/kernels/task-rules");
  const res = await fetchWithTimeout(url, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ task_rules: taskRules }),
  });
  if (!res.ok) throw new Error("设置失败");
  const out = await parseKernelJson<{ ok: boolean; task_rules: Record<string, string> }>(res, url);
  bustCache("kernels");
  return out;
}

export async function setKernelInjectContext(
  injectContext: KernelInjectContextMode,
): Promise<{ ok: boolean; inject_context: KernelInjectContextMode }> {
  const url = kernelEndpoint("/kernels/context-mode");
  const res = await fetchWithTimeout(url, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ inject_context: injectContext }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(typeof body?.detail === "string" ? body.detail : "设置失败");
  }
  const out = await parseKernelJson<{ ok: boolean; inject_context: KernelInjectContextMode }>(res, url);
  bustCache("kernels");
  return out;
}
