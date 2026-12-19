import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Editor } from "@tiptap/react";
import { MarkdownContent } from "@/components/chat/markdown";
import { markdownSourceReason, shareMarkdownExtensions } from "@ethan/shared/components/share-markdown-format";
import { markdownRemarkPlugins } from "@ethan/shared/lib/markdown";
import ReactMarkdown from "react-markdown";

describe("markdown single tilde", () => {
  it("keeps numeric ranges like 1~2 and 10~20 as plain text in chat markdown", async () => {
    const { container } = render(<MarkdownContent content={"只挑 1~2 和 10~20 次"} />);
    await screen.findByText(/10~20/);
    expect(container.querySelector("del, s")).toBeNull();
    expect(container.textContent).toContain("1~2");
    expect(container.textContent).toContain("10~20");
  });

  it("still renders double tilde as strikethrough", async () => {
    const { container } = render(<MarkdownContent content={"保留 ~~删除线~~ 样式"} />);
    await screen.findByText(/删除线/);
    expect(container.querySelector("del")).toHaveTextContent("删除线");
  });

  it("applies singleTilde false to shared remark plugin", () => {
    const { container } = render(
      <ReactMarkdown remarkPlugins={markdownRemarkPlugins()}>{"范围 1~2 和 10~20"}</ReactMarkdown>,
    );
    expect(container.querySelector("del, s")).toBeNull();
    expect(container.textContent).toContain("1~2");
  });

  it("wysiwyg editor parses single tilde as plain text and double tilde as strike", () => {
    const source = "范围 1~2 和 10~20，~~删除~~";
    const editor = new Editor({ extensions: shareMarkdownExtensions(), content: "", contentType: "markdown" });
    try {
      expect(markdownSourceReason(editor, source)).toBeNull();
      editor.commands.setContent(source, { contentType: "markdown", emitUpdate: false });
      const html = editor.getHTML();
      expect(html).toContain("1~2");
      expect(html).toContain("10~20");
      expect(html).toContain("<s>删除</s>");
      expect(editor.getMarkdown()).toBe(source);
    } finally {
      editor.destroy();
    }
  });
});
