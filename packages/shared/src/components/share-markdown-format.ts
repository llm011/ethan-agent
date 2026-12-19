import { StarterKit } from "@tiptap/starter-kit";
import { Markdown, MarkdownManager } from "@tiptap/markdown";
import { Marked, type Tokens } from "marked";
import { TableKit } from "@tiptap/extension-table";
import { TaskList } from "@tiptap/extension-task-list";
import { TaskItem } from "@tiptap/extension-task-item";
import type { Editor } from "@tiptap/react";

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
    Markdown.configure({ marked: createMarkedInstance() as unknown as typeof import("marked").marked }),
  ];
}

/** Reject unsupported syntax before it ever passes through the rich editor schema. */
export function markdownSourceReason(editor: Editor, source: string): string | null {
  try {
    const manager = editor.storage.markdown.manager;
    const tokens = manager.instance.lexer(source);
    const supported = new Set([
      "space", "paragraph", "heading", "text", "strong", "em", "del", "codespan",
      "code", "blockquote", "list", "list_item", "taskList", "taskItem", "hr", "br", "link", "escape", "table",
    ]);
    let unsupported = false;
    const visit = (value: unknown, inCode = false) => {
      if (!value || typeof value !== "object") return;
      if (Array.isArray(value)) { value.forEach((item) => visit(item, inCode)); return; }
      const token = value as Record<string, unknown>;
      if (typeof token.type === "string" && !supported.has(token.type)) unsupported = true;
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

    // Compare lexer structure, not bytes: harmless Markdown formatting changes are OK,
    // but lost links, code metadata, table alignment or list semantics are not.
    const fingerprint = (value: unknown): unknown => {
      if (Array.isArray(value)) return value.filter((item) => item?.type !== "space").map(fingerprint);
      if (!value || typeof value !== "object") return value;
      const token = value as Record<string, unknown>;
      const result: Record<string, unknown> = {};
      for (const key of Object.keys(token).sort()) {
        if (["raw", "links", "loose"].includes(key)) continue;
        if (key === "text" && token.tokens) continue;
        if (key === "text" && ["list", "list_item", "blockquote"].includes(String(token.type))) continue;
        result[key] = fingerprint(token[key]);
      }
      return result;
    };
    const normalized = manager.serialize(manager.parse(source));
    if (JSON.stringify(fingerprint(tokens)) !== JSON.stringify(fingerprint(manager.instance.lexer(normalized)))) {
      return "此内容转换后可能改变结构，已保留原文，请使用源码编辑。";
    }
    return null;
  } catch {
    return "此内容无法安全转换，已保留原文，请使用源码编辑。";
  }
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
