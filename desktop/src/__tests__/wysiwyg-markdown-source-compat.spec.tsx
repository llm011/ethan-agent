import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { Editor } from "@tiptap/react";
import { WysiwygMarkdownEditor } from "@ethan/shared/components/wysiwyg-markdown-editor";
import {
  canonicalizeKeys,
  markdownSourceReason,
  shareMarkdownExtensions,
  tokenFingerprint,
} from "@ethan/shared/components/share-markdown-format";

Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();
afterEach(cleanup);

function newEditor() {
  return new Editor({ extensions: shareMarkdownExtensions(), content: "", contentType: "markdown" });
}

function Controlled({ initial, onChange = vi.fn() }: { initial: string; onChange?: (v: string) => void }) {
  const [value, setValue] = useState(initial);
  return <WysiwygMarkdownEditor value={value} onChange={(next) => { setValue(next); onChange(next); }} ariaLabel="编辑内容" />;
}

describe("wysiwyg markdown source compatibility", () => {
  it.each([
    "参数 max_lines 和 a_b 都是 snake_case 标识符。",
    "prefix\n\n<!-- auto-supplement: 2026-09-06 -->\n\nsuffix",
    "比较 A > B 与 C < D，以及 a & b。",
    "- 第一项\n\n- 第二项",
    "- 第一项\n  - 子项\n- 第二项",
    "**粗体里有 __pycache__ 和 max_lines**",
    "正文\n\n- 第一项\n\n  - 子项包含 `inline_code`\n\n- 第二项",
  ])("keeps supported snake_case / html-comment markdown in wysiwyg: %s", (source) => {
    const editor = newEditor();
    try {
      expect(markdownSourceReason(editor, source)).toBeNull();
      editor.commands.setContent(source, { contentType: "markdown", emitUpdate: false });
      const output = editor.getMarkdown();
      // 输出仍是可安全再进入所见即所得的 markdown（不会来回抖动回退）。
      expect(markdownSourceReason(editor, output)).toBeNull();
      // 文本内容不丢：snake_case 标识符按字面保留（可能带 `\_` 转义）。
      if (source.includes("max_lines")) expect(output.replace(/\\_/g, "_")).toContain("max_lines");
      if (source.includes("<!-- auto-supplement: 2026-09-06 -->")) {
        expect(output).toContain("<!-- auto-supplement: 2026-09-06 -->");
        // 注释作为独立的 rawHtmlBlock 节点保留，不并入正文。
        expect(JSON.stringify(editor.getJSON())).toContain("rawHtmlBlock");
      }
    } finally {
      editor.destroy();
    }
  });

  it("keeps html comments as a rawHtmlBlock node and renders them back in markdown", () => {
    const source = "前文\n\n<!-- note: keep me -->\n\n后文";
    const editor = newEditor();
    try {
      editor.commands.setContent(source, { contentType: "markdown", emitUpdate: false });
      const json = editor.getJSON();
      const types = (json.content ?? []).map((n: { type?: string }) => n.type);
      expect(types).toEqual(["paragraph", "rawHtmlBlock", "paragraph"]);
      expect(editor.getHTML()).toContain("data-raw-html");
      expect(editor.getMarkdown()).toBe(source);
    } finally {
      editor.destroy();
    }
  });

  it("still rejects non-comment html, images, math and directives as unsupported", () => {
    const editor = newEditor();
    try {
      for (const source of [
        '<div>block html</div>',
        '<custom-card id="one">保留</custom-card>',
        "![图](https://example.com/a.png)",
        "数学 $x^2$",
        ":::custom\ncontent\n:::",
      ]) {
        const reason = markdownSourceReason(editor, source);
        expect(reason, source).not.toBeNull();
      }
    } finally {
      editor.destroy();
    }
  });

  it("does not flag escape/entity/loose-list differences as structural changes", () => {
    const editor = newEditor();
    try {
      const source = "run `a` then `b`\n\n- 第一项\n\n- 第二项\n\n> A > B\n\n**x __y__ z**";
      editor.commands.setContent(source, { contentType: "markdown", emitUpdate: false });
      const output = editor.getMarkdown();
      expect(markdownSourceReason(editor, output)).toBeNull();
      expect(JSON.stringify(canonicalizeKeys(tokenFingerprint(editor.storage.markdown.manager.instance.lexer(source)))))
        .toBe(JSON.stringify(canonicalizeKeys(tokenFingerprint(editor.storage.markdown.manager.instance.lexer(output)))));
    } finally {
      editor.destroy();
    }
  });

  it("keeps whitespace inside inline code and code blocks significant for the fingerprint", () => {
    const editor = newEditor();
    try {
      const a = tokenFingerprint(editor.storage.markdown.manager.instance.lexer("`a  b`"));
      const b = tokenFingerprint(editor.storage.markdown.manager.instance.lexer("`a b`"));
      expect(JSON.stringify(canonicalizeKeys(a))).not.toBe(JSON.stringify(canonicalizeKeys(b)));
      expect(JSON.stringify(canonicalizeKeys(a))).toContain("a  b");
    } finally {
      editor.destroy();
    }
  });

  it("shows the wysiwyg editor (not source fallback) for a document with snake_case and html comment", async () => {
    const doc = "## 标题\n\n参数 max_lines 和 a_b 的说明。\n\n<!-- note -->\n\n结尾";
    render(<Controlled initial={doc} />);
    // 不应该落到源码回退
    expect(screen.queryByRole("textbox", { name: /Markdown 源码/ })).toBeNull();
    const textbox = await screen.findByRole("textbox", { name: "编辑内容" });
    await waitFor(() => expect(textbox).toHaveTextContent("max_lines"));
    expect(textbox.querySelector("h2")).toHaveTextContent("标题");
  });
});
