import { Node, mergeAttributes } from "@tiptap/react";

/**
 * 块级 HTML 注释（如 `<!-- auto-supplement: 2026-09-06 -->`）节点。
 *
 * 技能、知识库等文档里常见自动生成的 HTML 注释（skill 升级时追加的标记）。
 * TipTap 的 schema 不认 `<...>`，默认解析会把它整个丢掉——一进所见即所得
 * 注释就没了。这里用一个 atom 节点原样保存原文，`renderMarkdown` 再原样吐回去，
 * 保证往返不丢内容。
 *
 * 只负责「注释」：其它 HTML（`<div>`、自定义标签等）仍然会被 markdownSourceReason
 * 判为不支持而留在源码模式，避免意外放宽。
 */
export function isHtmlCommentBlock(raw: string): boolean {
  return /^\s*<!--[\s\S]*-->\s*$/.test(raw);
}

export const RawHtmlBlock = Node.create({
  name: "rawHtmlBlock",
  group: "block",
  atom: true,
  selectable: true,
  addAttributes() {
    return { raw: { default: "" } };
  },
  parseHTML() {
    return [{ tag: "div[data-raw-html]" }];
  },
  renderHTML({ HTMLAttributes, node }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, { "data-raw-html": "", class: "raw-html-block" }),
      node.attrs.raw,
    ];
  },
  markdownTokenName: "html",
  parseMarkdown(token: { raw?: string; text?: string; block?: boolean } & Record<string, unknown>) {
    const raw = String(token.raw ?? token.text ?? "").replace(/\s+$/, "");
    // 只有 HTML 注释会被这个节点接住；其它块级 HTML 不归这里管（markdownSourceReason 会先拦）。
    // 返回 []（空数组）让 Tiptap 的 parseToken 视为"未处理"，回落到默认的 html 解析。
    if (!isHtmlCommentBlock(raw)) return [] as never;
    return { type: this.name, attrs: { raw } };
  },
  renderMarkdown(node: { attrs?: Record<string, unknown> }) {
    return String(node.attrs?.raw ?? "");
  },
});
