import { StarterKit } from "@tiptap/starter-kit";
import { Markdown, MarkdownManager } from "@tiptap/markdown";
import { Marked, type Tokens } from "marked";
import { TableKit } from "@tiptap/extension-table";
import { TaskList } from "@tiptap/extension-task-list";
import { TaskItem } from "@tiptap/extension-task-item";
import type { Editor } from "@tiptap/react";
import { RawHtmlBlock, isHtmlCommentBlock } from "./raw-html-block";

// Tiptap 3.34 序列化时会把所有 `~` 转义成 `\~`。单波浪线现在不是 Markdown 语法，
// 原样保留即可；只有连续两个以上的 `~` 需要转义，避免纯文本被重新解析成删除线。
let singleTildeEscapePatched = false;
function patchTiptapTildeEscaping() {
  if (singleTildeEscapePatched) return;
  singleTildeEscapePatched = true;
  const proto = MarkdownManager.prototype as unknown as { escapeMarkdownSyntax?: (text: string) => string };
  if (typeof proto.escapeMarkdownSyntax !== "function") return;
  proto.escapeMarkdownSyntax = (text: string) =>
    text.replace(/([\\`*_\[\]])/g, "\\$1").replace(/~{2,}/g, (run) => "\\~".repeat(run.length));
}

// 只把双波浪线 `~~text~~` 当删除线；单波浪线在中文区间写法（1~2、10~20）里很常见，
// 不能让 marked 把成对的单个 `~` 当成删除线。
function createMarkedInstance() {
  const instance = new Marked({ gfm: true, breaks: false });
  instance.use({
    tokenizer: {
      del(src: string, maskedSrc: string, prevChar?: string): Tokens.Del | undefined {
        if (!src.startsWith("~~")) return undefined;
        const proto = Object.getPrototypeOf(this) as {
          del?: (this: unknown, s: string, m: string, p?: string) => Tokens.Del | undefined;
        };
        return proto.del?.call(this, src, maskedSrc, prevChar);
      },
    },
  });
  return instance;
}

export function shareMarkdownExtensions() {
  patchTiptapTildeEscaping();
  return [
    StarterKit.configure({
      underline: false,
      trailingNode: false,
      link: { openOnClick: false, autolink: false, protocols: ["https", "http", "mailto"] },
    }),
    TableKit.configure({ table: { resizable: false, renderWrapper: true } }),
    TaskList,
    TaskItem.configure({ nested: true }),
    RawHtmlBlock,
    Markdown.configure({ marked: createMarkedInstance() as unknown as typeof import("marked").marked }),
  ];
}

/** 递归按 key 排序，保证 JSON.stringify 的结果与对象构建顺序无关。 */
export function canonicalizeKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalizeKeys);
  if (!value || typeof value !== "object") return value;
  const obj = value as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const key of Object.keys(obj).sort()) out[key] = canonicalizeKeys(obj[key]);
  return out;
}

/** 结构指纹：把 lexer token 树归一到可比形态（忽略空白/转义/实体/松散列表等无害差异）。 */
export function tokenFingerprint(value: unknown): unknown {
  if (Array.isArray(value)) {
    const mapped = value.filter((item: { type?: string } | null) => item?.type !== "space").map((item) => tokenFingerprint(item));
    return collapseTextRuns(normalizeListItems(mapped));
  }
  if (!value || typeof value !== "object") return value;
  const token = value as Record<string, unknown>;
  const result: Record<string, unknown> = {};
  for (const key of Object.keys(token).sort()) {
    if (["raw", "links", "loose", "escaped"].includes(key)) continue;
    if (key === "text" && token.tokens) continue;
    if (key === "text" && ["list", "list_item", "blockquote"].includes(String(token.type))) continue;
    // null 与「没有该字段」等价（如链接 title：原文 undefined、序列化后 null）。
    if (token[key] === null || token[key] === undefined) continue;
    const isCodeToken = token.type === "code" || token.type === "codespan";
    result[key] = key === "text" && typeof token[key] === "string"
      ? (isCodeToken ? decodeHtmlEntities(token[key] as string) : normalizeFingerprintText(decodeHtmlEntities(token[key] as string)))
      : tokenFingerprint(token[key]);
  }
  if (token.type === "escape") return { type: "text", text: String(token.text ?? token.raw ?? "") };
  if (token.type === "html" && typeof result.text === "string") {
    result.text = (result.text as string).replace(/\s+$/, "");
  }
  if (token.type === "strong" && Array.isArray(result.tokens)) {
    result.tokens = collapseTextRuns(
      (result.tokens as unknown[]).map((child) => {
        const c = child as Record<string, unknown> | null;
        if (c && c.type === "strong") return { type: "text", text: strongPlainText(c) };
        return child;
      }),
    );
  }
  // 键顺序固定（上面的后置赋值会把 tokens 挪到末尾，导致 JSON.stringify 结果不稳）。
  const sorted: Record<string, unknown> = {};
  for (const key of Object.keys(result).sort()) sorted[key] = result[key];
  return sorted;
}

/** Reject unsupported syntax before it ever passes through the rich editor schema. */
export function markdownSourceReason(editor: Editor, source: string): string | null {
  try {
    const manager = editor.storage.markdown.manager;
    const tokens = manager.instance.lexer(source);
    const supported = new Set([
      "space", "paragraph", "heading", "text", "strong", "em", "del", "codespan",
      "code", "blockquote", "list", "list_item", "taskList", "taskItem", "hr", "br", "link", "escape", "table",
      "html",
    ]);
    let unsupported = false;
    const visit = (value: unknown, inCode = false) => {
      if (!value || typeof value !== "object") return;
      if (Array.isArray(value)) { value.forEach((item) => visit(item, inCode)); return; }
      const token = value as Record<string, unknown>;
      if (typeof token.type === "string" && !supported.has(token.type)) unsupported = true;
      // html token 只放行「块级 HTML 注释」：它由 RawHtmlBlock 节点原样保留。其它 HTML
      // （<div>、自定义标签、行内 html…）schema 表示不了，仍留在源码模式。
      if (token.type === "html" && !(token.block === true && isHtmlCommentBlock(String(token.raw ?? token.text ?? "")))) {
        unsupported = true;
      }
      const code = inCode || token.type === "code" || token.type === "codespan";
      // Math, directives and footnotes are not representable by the editor schema.
      if (!code && token.type === "text" && !token.tokens && typeof token.raw === "string" && /\$|\\\(|\\\[|\[\^|^\s*:::/m.test(token.raw)) unsupported = true;
      if (token.type === "link" && typeof token.href === "string" && !isSafeMarkdownLink(token.href)) unsupported = true;
      for (const [key, child] of Object.entries(token)) {
        if (["tokens", "items", "header", "rows"].includes(key)) visit(child, code);
      }
    };
    visit(tokens);
    if (Object.keys(tokens.links ?? {}).length) unsupported = true;
    if (unsupported) return "包含暂不支持的 Markdown 结构，已保留原文，请使用源码编辑。";

    const normalized = manager.serialize(manager.parse(source));
    if (JSON.stringify(canonicalizeKeys(tokenFingerprint(tokens))) !== JSON.stringify(canonicalizeKeys(tokenFingerprint(manager.instance.lexer(normalized))))) {
      return "此内容转换后可能改变结构，已保留原文，请使用源码编辑。";
    }
    return null;
  } catch {
    return "此内容无法安全转换，已保留原文，请使用源码编辑。";
  }
}

/** 把数组里连续的纯文本节点（text / escape 归一后的 text）合并成一个。 */
function collapseTextRuns(items: unknown[]): unknown[] {
  const out: unknown[] = [];
  for (const item of items) {
    const last = out.length ? (out[out.length - 1] as Record<string, unknown>) : null;
    const cur = item as Record<string, unknown> | null;
    const isPlainText = (v: Record<string, unknown> | null) =>
      !!v && v.type === "text" && typeof v.text === "string" && !v.tokens && !v.marks;
    if (isPlainText(cur) && isPlainText(last)) {
      out[out.length - 1] = { type: "text", text: String(last!.text) + String(cur!.text) };
    } else {
      out.push(item);
    }
  }
  return out;
}

/**
 * 归一化「松散列表 vs 紧凑列表」的 token 形态：松散列表的 list_item.tokens 首个
 * 元素是 `paragraph`（带 inline tokens），紧凑列表直接把它变成 `text` 包着同样的
 * inline tokens。语义相同，比较指纹前把 paragraph 统一成 text 形态。
 */
function normalizeListItems(items: unknown[]): unknown[] {
  return items.map((item) => {
    const t = item as Record<string, unknown> | null;
    if (!t || t.type !== "list_item" || !Array.isArray(t.tokens)) return item;
    const tokens = t.tokens.map((child) => {
      const c = child as Record<string, unknown> | null;
      if (c && c.type === "paragraph" && Array.isArray(c.tokens)) {
        return { type: "text", tokens: c.tokens };
      }
      return child;
    });
    return { ...t, tokens };
  });
}

/** 指纹比较用：压缩空白（表格单元格/列表项里 TipTap 会多出空格），不影响"失去结构"的判断。 */
function normalizeFingerprintText(text: string): string {
  return text.replace(/\s+/g, " ");
}

/** 收集一个 strong token 里所有的纯文本（用于拍平嵌套 strong）。 */
function strongPlainText(token: Record<string, unknown>): string {
  if (typeof token.text === "string") return token.text;
  if (Array.isArray(token.tokens)) return token.tokens.map((t) => strongPlainText(t as Record<string, unknown>)).join("");
  return "";
}

/** 解码 HTML 实体（&gt; &lt; &amp; &#NN; &quot;），用于把 TipTap 的实体编码与原文对齐。 */
function decodeHtmlEntities(text: string): string {
  return text.replace(/&(?:#(\d{1,7})|#[xX]([0-9a-fA-F]{1,6})|(lt|gt|quot|amp));/g, (match, dec, hex, name) => {
    if (dec !== undefined) return String.fromCodePoint(Number(dec));
    if (hex !== undefined) return String.fromCodePoint(parseInt(hex, 16));
    return name === "lt" ? "<" : name === "gt" ? ">" : name === "quot" ? '"' : "&";
  });
}

/** Compute a paste against a detached transaction: no live update, selection or history changes. */
export function pasteMarkdownAtSelection(editor: Editor, raw: string): string {
  const { state } = editor;
  const { from, to } = state.selection;
  // Ctrl+A must not retain any part of the previous (possibly sensitive) document.
  if (from <= 1 && to >= state.doc.content.size - 1) return raw;
  let marker: string;
  const current = editor.getMarkdown();
  do { marker = `SHAREPASTE${globalThis.crypto.randomUUID().replaceAll("-", "")}END`; }
  while (current.includes(marker) || raw.includes(marker));
  const detached = state.tr.replaceSelectionWith(state.schema.text(marker), false);
  const markdown = editor.storage.markdown.manager.serialize(detached.doc.toJSON());
  // The sentinel is plain text, contains no Markdown delimiters, and is unique.
  // Serialize only the cloned document, then substitute raw syntax verbatim.
  return markdown.replace(marker, () => raw);
}

export function isSafeMarkdownLink(href: string): boolean {
  const clean = href.trim();
  // Relative URLs and fragments are permitted; schemes must be explicit allowlisted.
  if (/[\u0000- \u007f]/.test(clean) || clean.startsWith("//")) return false;
  const scheme = /^([a-z][a-z\d+.-]*):/i.exec(clean)?.[1]?.toLowerCase();
  return !scheme || ["http", "https", "mailto"].includes(scheme);
}
