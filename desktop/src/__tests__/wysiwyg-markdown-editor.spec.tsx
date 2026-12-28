import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { WysiwygMarkdownEditor } from "@ethan/shared/components/wysiwyg-markdown-editor";

Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();
afterEach(cleanup);

function Controlled({ initial, onChange = vi.fn() }: { initial: string; onChange?: (v: string) => void }) {
  const [value, setValue] = useState(initial);
  return <WysiwygMarkdownEditor value={value} onChange={(next) => { setValue(next); onChange(next); }} ariaLabel="编辑内容" />;
}

describe("WysiwygMarkdownEditor", () => {
  it("renders toolbar and applies heading/list actions", async () => {
    const changed = vi.fn();
    render(<Controlled initial="hello" onChange={changed} />);
    const textbox = await screen.findByRole("textbox", { name: "编辑内容" });
    await waitFor(() => expect(textbox).toHaveTextContent("hello"));
    fireEvent.click(screen.getByRole("button", { name: "二级标题" }));
    await waitFor(() => expect(changed).toHaveBeenLastCalledWith("## hello"));
    fireEvent.click(screen.getByRole("button", { name: "无序列表" }));
    await waitFor(() => expect(changed.mock.lastCall?.[0]).toContain("hello"));
  });

  it("renders markdown shortcuts as rich text when input contains ## heading", async () => {
    render(<Controlled initial="## 标题" />);
    const textbox = await screen.findByRole("textbox", { name: "编辑内容" });
    await waitFor(() => expect(textbox.querySelector("h2")).toHaveTextContent("标题"));
  });

  it("keeps unsupported markdown in source mode instead of dropping it", async () => {
    render(<WysiwygMarkdownEditor value="![图](https://example.com/a.png) 和 $x^2$" onChange={vi.fn()} ariaLabel="编辑内容" />);
    const source = await screen.findByRole("textbox", { name: /Markdown 源码/ });
    expect(source).toHaveValue("![图](https://example.com/a.png) 和 $x^2$");
    expect(screen.getByRole("status")).toHaveTextContent("保留原文");
  });

  it("caps source mode border/radius removal to the maxHeight (expanded composer) variant", async () => {
    const cappedView = render(
      <WysiwygMarkdownEditor value="源码内容" onChange={vi.fn()} ariaLabel="限高编辑" maxHeight="50vh" />
    );
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    const capped = await screen.findByRole("textbox", { name: /限高编辑（Markdown 源码）/ });
    // Prism Textarea 自带 border/rounded；限高展开态与富文本区视觉对齐，需在本组件层盖掉。
    // 只去边框/圆角，保留 Prism 原生 focus-visible 焦点环作为键盘焦点提示。
    expect(capped).toHaveClass("border-0", "rounded-none");
    expect(capped).toHaveClass("resize-none", "overflow-y-auto");
    expect(capped).not.toHaveClass("resize-y");
    cappedView.unmount();

    // 普通编辑器（不传 maxHeight）保留 Prism 默认边框/圆角与 resize-y。
    render(<WysiwygMarkdownEditor value="源码内容" onChange={vi.fn()} ariaLabel="普通编辑" />);
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    const normal = await screen.findByRole("textbox", { name: /普通编辑（Markdown 源码）/ });
    expect(normal).not.toHaveClass("border-0");
    expect(normal).not.toHaveClass("rounded-none");
    expect(normal).toHaveClass("resize-y");
  });

  it("does not clear initial content on undo and supports external value sync", async () => {
    const changed = vi.fn();
    const { rerender } = render(<WysiwygMarkdownEditor value="原内容" onChange={changed} ariaLabel="编辑内容" />);
    const textbox = await screen.findByRole("textbox", { name: "编辑内容" });
    await waitFor(() => expect(textbox).toHaveTextContent("原内容"));
    expect(screen.getByRole("button", { name: "撤销" })).toBeDisabled();
    rerender(<WysiwygMarkdownEditor value="新内容" onChange={changed} ariaLabel="编辑内容" />);
    await waitFor(() => expect(textbox).toHaveTextContent("新内容"));
  });
});
