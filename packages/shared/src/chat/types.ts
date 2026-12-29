import type { ToolStep } from "../components/tool-timeline";

export interface Usage {
  input: number;
  output: number;
  cache: number;
}

export interface Quote {
  role: "user" | "assistant";
  content: string;
  message_id?: number;  // 被引用消息的后端行 id；精简模式按此精确定位该消息以附上 tool 调用/文件路径
}

// 聊天附件（非图片，上传的文档等）。正文落在服务端 ~/.ethan/uploads/<session_id>/，
// DB 只存这份元数据；rel_path 用于拼 /api/assets/uploads/<rel_path> 直接访问。
export interface ChatFile {
  name: string;
  path: string;      // 服务端绝对路径（模型 file_read 用）
  rel_path?: string; // 老数据没有，只有 path：此时不可直接访问
  size?: number;
  media_type?: string;
}

export interface PendingFile {
  name: string;
  path: string;
  isImage?: boolean;
  dataUrl?: string;  // Blob URL 或 base64 dataUrl，用于渲染预览
  file?: File;       // 原始 File 引用，发送时按需读取 base64，避免常驻内存
  size?: number;     // 字节数（非图片附件：上传接口返回），chip 上展示
  relPath?: string;  // uploads/ 下的相对路径（非图片附件）：拼 /api/assets/uploads/<relPath>
}

export interface SkillMatch {
  name: string;
  is_default?: boolean;
}

export interface McpApp {
  uri: string;               // ui:// 资源 URI，前端按此拉取 HTML 模板（/api/ui-resources/read）
  data?: Record<string, unknown>;  // 传给 iframe 的数据（postMessage init）
  html?: string;             // 兼容字段：旧数据可能内联 html；新链路留空，按 uri 拉取
  csp?: Record<string, string[]>;
}

// 搜索结果卡片（web_search 工具产出）
export interface SearchResultCard {
  type: "search_result";
  title: string;
  url: string;
  snippet: string;
  engine: string;        // google/bing/duckduckgo/searxng/tavily/rss
  published: string;     // 新闻才有，如 "2024-01-01"
  source: string;        // RSS 来源（Google News/百度新闻）
}

// 图片卡片（image_search 工具产出）
export interface ImageCard {
  type: "image";
  title: string;
  url: string;          // 图片远程 URL
  local_path: string;   // 下载模式才有，如 "/tmp/ethan_images/img_xxx.jpg"
  source: string;       // bing images/flickr/openverse 等
  page_url: string;     // 来源页面 URL
  width: number | null;
  height: number | null;
  size_kb: number | null;
}

// 文件卡片（deliver_file 工具产出）
export interface FileCard {
  type: "file";
  filename: string;
  title?: string;
  path: string;          // 服务器本地路径（仅用于拼 /api/files URL 参数）
  size_kb: number | null;
  kind: string;          // pptx / pdf / ...
  project_dir?: string;  // pptx 项目目录（含 deck.json + pages/ 时存在，可预览）
  page_count?: number;
}

// 结构化卡片数据（web_search/image_search/deliver_file 工具产出）
export type CardData = SearchResultCard | ImageCard | FileCard;

export interface Message {
  /** Present only on a live native stream that accepts supplemental images. */
  supplementImageRunId?: string;
  supplementImageCapability?: string;
  role: "user" | "assistant";
  // 后端消息行 id（落库后才有），标注按此持久化。
  // 流式期间占位消息会先用 `tmp:xxx` 形式的临时 id（见 @ethan/shared/chat/history），
  // 这样气泡从第一帧起就有稳定 key；后端返回真实 id 后再提升成数字。
  id?: number | string;
  content: string;
  files?: ChatFile[];  // 本条消息附带的非图片附件
  toolSteps?: ToolStep[];
  toolsExpanded?: boolean;
  created_at?: number;
  usage?: Usage;
  ttft?: number;
  ttfb_ms?: number;
  total_ms?: number;
  thought?: string;
  intermediateOutput?: string;
  intermediateBlobId?: number;
  intermediateContent?: string;
  intermediateLoading?: boolean;
  intermediateError?: string;
  quote?: Quote;
  a2ui?: unknown[];  // ui_card 工具产出的 A2UI envelope 列表，渲染成卡片
  mcpApps?: McpApp[];  // 工具 UI 资源，前端按 uri 拉取模板后在 iframe 沙箱渲染
  images?: PendingFile[];  // 发送时附带的图片
  matchedSkills?: SkillMatch[];  // 本次对话命中的 Skill 列表，用于可视化
  cards?: CardData[];  // 结构化卡片数据（web_search/image_search 产出）
  model?: string;
  status?: string;  // running | completed | interrupted | stopped | incomplete
  error?: string;  // 中断/失败原因（独立字段，区别于 content 正文），message-bubble 据此展示「任务已中断 + 原因」
}
