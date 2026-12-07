import React, { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Editor } from "@tiptap/react";
import { ShareMarkdownEditor } from "@ethan/shared/components/share-markdown-editor";
import { isSafeMarkdownLink, markdownSourceReason, shareMarkdownExtensions } from "@ethan/shared/components/share-markdown-format";

// jsdom has no layout APIs; ProseMirror uses Range geometry when focusing.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();
afterEach(cleanup);
function Controlled({ initial, onChange = vi.fn() }: { initial: string; onChange?: (value: string) => void }) {
  const [value, setValue] = useState(initial);
  return <ShareMarkdownEditor value={value} onChange={(next) => { setValue(next); onChange(next); }} />;
}
function instance() { return new Editor({ extensions: shareMarkdownExtensions(), content: "", contentType: "markdown" }); }

describe("ShareMarkdownEditor roundtrip", () => {
  it.each([
    "# 标题\n\n普通 **粗体**、*斜体* 和 ~~删除~~。",
    "- 第一项\n- 第二项\n\n1. 一\n2. 二",
    "- [x] 已完成\n- [ ] 未完成",
    "```typescript\nconst x = '<script>';\n```",
    "[链接](https://example.com) 和 `inline`",
    "| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 2 |",
    "> 引用\n\n---",
    "| aligned |\n| :---: |\n| text |",
    "```math\n$x^2$\n```",
    "- parent\n  - child",
  ])("preserves supported structure: %s", (source) => {
    const editor = instance();
    try {
      expect(markdownSourceReason(editor, source)).toBeNull();
      editor.commands.setContent(source, { contentType: "markdown", emitUpdate: false });
      const output = editor.getMarkdown();
      const json = editor.getJSON();
      editor.commands.setContent(output, { contentType: "markdown", emitUpdate: false });
      expect(editor.getJSON()).toEqual(json);
    } finally { editor.destroy(); }
  });

  it.each([
    "![image](https://example.com/a.png)", "<custom-card id=\"one\">保留</custom-card>",
    "数学 $x^2$", "[^note]: 备注\n\n引用[^note]", ":::custom\ncontent\n:::" ,
    "[ref][id]\n\n[id]: https://example.com", "[危险](javascript:alert(1))",
  ])("keeps unsupported structure in source: %s", async (source) => {
    const onChange = vi.fn();
    const { container } = render(<Controlled initial={source} onChange={onChange} />);
    await waitFor(() => expect(screen.getByRole("textbox", { name: /Markdown 源码/ })).toHaveValue(source));
    expect(onChange).not.toHaveBeenCalled();
    expect(container.querySelector(".share-markdown-editor")).toHaveAttribute("data-share-control", "true");
    fireEvent.click(screen.getByRole("button", { name: "所见即所得" }));
    expect(screen.getByRole("textbox", { name: /Markdown 源码/ })).toHaveValue(source);
  });
});

describe("ShareMarkdownEditor interaction", () => {
  it("does not normalize the input on mount; edits and undo emit Markdown", async () => {
    const changed = vi.fn();
    render(<Controlled initial="plain text" onChange={changed} />);
    const textbox = await screen.findByRole("textbox", { name: "编辑分享内容" });
    await waitFor(() => expect(textbox).toHaveTextContent("plain text"));
    expect(changed).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "标题" }));
    await waitFor(() => expect(changed).toHaveBeenLastCalledWith("## plain text"));
    fireEvent.click(screen.getByRole("button", { name: "撤销" }));
    await waitFor(() => expect(changed).toHaveBeenLastCalledWith("plain text"));
  });

  it("syncs external value and supports exact source edits", async () => {
    const onChange = vi.fn();
    const { rerender } = render(<ShareMarkdownEditor value="first" onChange={onChange} />);
    await screen.findByText("first");
    rerender(<ShareMarkdownEditor value="second" onChange={onChange} />);
    await screen.findByText("second");
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    fireEvent.change(screen.getByRole("textbox", { name: /Markdown 源码/ }), { target: { value: "custom\n\n\n" } });
    expect(onChange).toHaveBeenLastCalledWith("custom\n\n\n");
  });

  it("pastes text only and never executes clipboard HTML", async () => {
    const changed = vi.fn();
    const { container } = render(<Controlled initial="safe" onChange={changed} />);
    const textbox = await screen.findByRole("textbox", { name: "编辑分享内容" });
    await screen.findByText("safe");
    fireEvent.paste(textbox, { clipboardData: { getData: (type: string) => type === "text/plain" ? "**bold**" : '<img src=x onerror="alert(1)"><script>alert(1)</script>' } });
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(container.querySelector("img, script")).toBeNull();
    expect(changed.mock.lastCall?.[0]).toContain("**bold**");
  });

  it("unsupported pasted Markdown is preserved in source without schema loss", async () => {
    render(<Controlled initial="safe" />);
    const textbox = await screen.findByRole("textbox", { name: "编辑分享内容" });
    await screen.findByText("safe");
    (textbox as HTMLElement & { editor: Editor }).editor.commands.setTextSelection(1);
    fireEvent.paste(textbox, { clipboardData: { getData: () => "<unknown>keep me</unknown>" } });
    await waitFor(() => expect(screen.getByRole("textbox", { name: /Markdown 源码/ })).toHaveValue("<unknown>keep me</unknown>safe"));
  });

  it.each([
    { name: "full selection replaces sensitive content", from: 1, to: 18, expected: "<unknown>raw $&</unknown>" },
    { name: "partial selection only replaces its range", from: 8, to: 11, expected: "prefix <unknown>raw $&</unknown> suffix" },
    { name: "collapsed selection inserts at the cursor", from: 8, to: 8, expected: "prefix <unknown>raw $&</unknown>OLD suffix" },
  ])("unsupported paste: $name", async ({ from, to, expected }) => {
    const onChange = vi.fn();
    render(<Controlled initial="prefix OLD suffix" onChange={onChange} />);
    const textbox = await screen.findByRole("textbox", { name: "编辑分享内容" });
    await screen.findByText("prefix OLD suffix");
    const editor = (textbox as HTMLElement & { editor: Editor }).editor;
    editor.commands.setTextSelection({ from, to });
    const docBefore = editor.getJSON();
    const selectionBefore = editor.state.selection.toJSON();
    const canUndo = editor.can().undo();
    fireEvent.paste(textbox, { clipboardData: { getData: () => "<unknown>raw $&</unknown>" } });
    await waitFor(() => expect(screen.getByRole("textbox", { name: /Markdown 源码/ })).toHaveValue(expected));
    expect(onChange).toHaveBeenCalledExactlyOnceWith(expected);
    expect(editor.getJSON()).toEqual(docBefore);
    expect(editor.state.selection.toJSON()).toEqual(selectionBefore);
    expect(editor.can().undo()).toBe(canUndo);
  });

  it("disables editing and all mutation controls", async () => {
    const onChange = vi.fn();
    render(<ShareMarkdownEditor value="read only" onChange={onChange} disabled />);
    const textbox = await screen.findByRole("textbox", { name: "编辑分享内容" });
    expect(textbox).toHaveAttribute("contenteditable", "false");
    screen.getAllByRole("button").forEach((button) => expect(button).toBeDisabled());
    fireEvent.paste(textbox, { clipboardData: { getData: () => "mutation" } });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("rejects dangerous URL schemes", () => {
    ["javascript:alert(1)", "data:text/html,a", "vbscript:a", "//evil.test", "java\nscript:alert(1)"].forEach((url) => expect(isSafeMarkdownLink(url)).toBe(false));
    ["https://example.com", "mailto:a@b.com", "/relative", "#heading"].forEach((url) => expect(isSafeMarkdownLink(url)).toBe(true));
  });
});
