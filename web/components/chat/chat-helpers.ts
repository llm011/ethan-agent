import type { Message } from "@ethan/shared/chat/types";
import type { PendingFile, ChatFile } from "@ethan/shared/chat/types";
import { assetUrl } from "@/lib/api-base";

export async function pendingFileToImagePayload(img: PendingFile): Promise<{ data: string; media_type: string }> {
  if (img.file) {
    const dataUrl: string = await new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(r.result as string);
      r.onerror = () => reject(r.error);
      r.readAsDataURL(img.file!);
    });
    return {
      data: dataUrl.split(",")[1] ?? "",
      media_type: img.file.type || "image/png",
    };
  }
  return {
    data: img.dataUrl?.split(",")[1] ?? "",
    media_type: img.dataUrl?.split(";")[0].replace("data:", "") ?? "image/png",
  };
}

/** PendingFile[] → 发给后端的附件元数据（只传元信息，正文留在服务端 uploads/）。 */
export function toChatFiles(files: PendingFile[]): ChatFile[] {
  return files
    .filter((f) => !f.isImage)
    .map((f) => ({ name: f.name, path: f.path, rel_path: f.relPath, size: f.size }));
}

export function revokePendingBlobUrls(files: PendingFile[]) {
  for (const f of files) {
    if (f.dataUrl?.startsWith("blob:")) URL.revokeObjectURL(f.dataUrl);
  }
}

/** 从历史消息里累计 token 用量（缓存命中路径与网络加载路径共用）。 */
export function historicUsageOf(detail: { messages: any[] }): { input: number; output: number; cache: number } {
  return detail.messages
    .filter((m: any) => m.role === "assistant" && m.usage)
    .reduce((acc: any, m: any) => ({
      input: acc.input + (m.usage.input || 0),
      output: acc.output + (m.usage.output || 0),
      cache: acc.cache + (m.usage.cache || 0),
    }), { input: 0, output: 0, cache: 0 });
}

// 清洗后的占位标题：去 markdown 标记 / 命令前缀，截断 40 字
// 与后端 _auto_title 逻辑对齐，让前端 0ms 显示可读标题
export function placeholderTitle(text: string): string {
  let t = text.trim();
  t = t.replace(/[*#`_~]/g, '');
  t = t.replace(/^\/(?:help|new|model|token|btw|stop)\s+/, '');
  t = t.replace(/\n/g, ' ').trim();
  if (!t) t = text.trim().replace(/\n/g, ' ');
  return t.slice(0, 40) + (t.length > 40 ? '…' : '');
}

// 判定首条 query 是否"信息量足够"直接当标题（不等模型智能标题）。
// 阈值与后端 chat.py 首轮 init_title 阈值保持一致：
//   - 中文字符（含日韩语）≥ 10
//   - 或英文（含数字）单词 ≥ 6
//   - 或混用汇总（_count_content 等价）≥ 10
// 短消息（"你好"/"hi"/"测试"）保持"新对话"，避免把无信息的问候当永久标题。
export function isFirstQuerySignificant(text: string): boolean {
  const t = text?.trim() ?? "";
  if (!t) return false;
  // CJK + 假名 + 谚文
  const cjk = (t.match(/[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]/g) || []).length;
  if (cjk >= 10) return true;
  // 去掉 CJK 后按空格分词，取带字母/数字的 token
  const nonCjk = t.replace(/[\u4e00-\u9fff\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]/g, " ");
  const words = nonCjk.split(/\s+/).filter(w => w && /[A-Za-z0-9]/.test(w));
  if (words.length >= 6) return true;
  // 兜底：混用汇总 ≥10（与后端 _count_content 等价）
  return cjk + words.length >= 10;
}

// 老会话（files 字段落库之前）只在正文里留了 `[Uploaded file: 名字 at 路径]` 前缀。
// 不改库，这里解析出来回填成附件 chip——没有 rel_path 所以不可点，但至少能看见带过什么文件。
const LEGACY_UPLOAD_RE = /^\[Uploaded file: (.+?) at (.+?)\]$/;

export function legacyFilesFromContent(content: string): ChatFile[] {
  if (!content || !content.startsWith("[Uploaded file: ")) return [];
  const out: ChatFile[] = [];
  for (const line of content.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) break; // 前缀块结束
    const m = LEGACY_UPLOAD_RE.exec(trimmed);
    if (!m) break;
    out.push({ name: m[1], path: m[2] });
  }
  return out;
}

// SessionDetail.messages → 组件内 Message[]（fetchSession 初次加载 + 重连失败兜底共用）
export function mapDetailMessages(detail: { messages: any[] }): Message[] {
  return detail.messages.map((m: any) => ({
    role: m.role,
    id: m.id ?? undefined,
    content: m.content,
    created_at: m.created_at,
    usage: m.usage || undefined,
    intermediateBlobId: m.intermediate_blob_id || undefined,
    quote: m.quote || undefined,
    // 非图片附件：优先用落库的 files；老会话（无该字段）从正文前缀回填，刷新后也能看到 📎
    files: (m.files && m.files.length > 0)
      ? m.files.map((f: any) => ({
          name: f.name,
          path: f.path,
          rel_path: f.rel_path || undefined,
          size: f.size ?? undefined,
          media_type: f.media_type || undefined,
        }))
      : (m.role === "user" ? legacyFilesFromContent(m.content) : []),
    images: m.images && m.images.length > 0
      ? m.images.map((img: any) => ({
          name: "",
          path: "",
          isImage: true,
          dataUrl: img.url
            ? assetUrl(img.url)
            : img.data
              ? `data:${img.media_type || "image/png"};base64,${img.data}`
              : img.dataUrl,
        }))
      : undefined,
    toolSteps: m.tool_steps && m.tool_steps.length > 0
      ? m.tool_steps.map((s: any) => ({
          id: s.id,
          tool: s.tool,
          args: s.args,
          intent: s.intent,
          state: s.state as "running" | "done" | "error",
          duration_ms: s.duration_ms,
          gen_ms: s.gen_ms ?? undefined,
          ended_at: s.ended_at ?? undefined,
          result_preview: s.result_preview,
          progress_call_id: s.progress_call_id,
          public_progress: s.public_progress,
          result_detail: s.result_detail,
          thought: s.thought,
          entity_type: s.entity_type,
          entity_id: s.entity_id,
          injected: s.injected,
          sub_steps: s.sub_steps?.map((ss: any) => ({
            tool: ss.tool,
            args: ss.args,
            state: ss.state as "running" | "done" | "error",
            duration_ms: ss.duration_ms ?? undefined,
            result_preview: ss.result_preview,
          })),
        }))
      : undefined,
    toolsExpanded: false,
    a2ui: m.a2ui && m.a2ui.length > 0 ? m.a2ui : undefined,
    mcpApps: m.mcp_apps && m.mcp_apps.length > 0 ? m.mcp_apps : undefined,
    cards: m.cards && m.cards.length > 0 ? m.cards : undefined,
    matchedSkills: m.matched_skills || undefined,
    ttfb_ms: m.ttfb_ms ?? undefined,
    total_ms: m.total_ms ?? undefined,
    model: m.model || undefined,
    status: m.status || undefined,
    error: m.error || undefined,
  }));
}
