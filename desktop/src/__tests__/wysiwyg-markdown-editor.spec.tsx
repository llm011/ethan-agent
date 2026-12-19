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
