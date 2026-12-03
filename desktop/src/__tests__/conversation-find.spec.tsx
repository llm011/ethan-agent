import { useRef, useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConversationFindBox, literalMatches, useConversationFind } from "@ethan/shared/chat/conversation-find";
import { findRenderedText, paintFindRanges } from "@ethan/shared/chat/find-dom";
import { applyHighlights } from "@ethan/shared/lib/highlight";
import { keepFindPrefix, mergeFindHistory } from "@ethan/shared/chat/find-history";
import { MessageList } from "@/components/chat/message-list";
import type { Message } from "@ethan/shared/chat/types";

vi.mock("@/components/chat/message-bubble", () => ({ MessageBubble: ({ msg }: { msg: Message }) => <p>{msg.content}</p> }));
vi.stubGlobal("IntersectionObserver", class { observe() {} disconnect() {} });
const highlights = new Map<string, { ranges: Range[] }>();
vi.stubGlobal("CSS", { highlights });
vi.stubGlobal("Highlight", class { ranges: Range[]; constructor(...ranges: Range[]) { this.ranges = ranges; } });
Range.prototype.getBoundingClientRect = () => ({ top: 0, left: 0 } as DOMRect);
afterEach(() => { cleanup(); highlights.clear(); });
const m = (id: number, content: string): Message => ({ id, role: "assistant", content });

function Harness({ sid = "a", enabled = true, load = async () => {}, initial = [m(40, "last needle needle")] }: {
  sid?: string; enabled?: boolean; load?: () => Promise<void>; initial?: Message[];
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  const [messages, setMessages] = useState(initial);
  const find = useConversationFind({ sessionKey: sid, messages, enabled, rootRef, loadHistory: async () => {
    await load();
    setMessages(prev => mergeFindHistory(prev, Array.from({ length: 40 }, (_, i) => m(i + 1, i === 0 ? "old Needle" : `message ${i}`))));
  } });
  return <><input aria-label="sidebar" /><div ref={rootRef}>
    <ConversationFindBox find={find} /><MessageList messages={messages} streaming find={find} />
    <button onClick={() => setMessages(prev => [...prev, m(41, "stream needle")])}>stream</button>
  </div></>;
}
function open(meta = false) { fireEvent.keyDown(window, { key: "f", ctrlKey: !meta, metaKey: meta }); }

describe("conversation find", () => {
  it("matches literals, case insensitively with exact offsets, not regex", () => {
    expect(literalMatches("A.* a.*", "a.*")).toEqual([{ start: 0, end: 3 }, { start: 4, end: 7 }]);
    expect(literalMatches("İ x x", "x")).toEqual([{ start: 2, end: 3 }, { start: 4, end: 5 }]);
    expect(literalMatches("aaa", "aa")).toHaveLength(1);
    expect(literalMatches("anything", "")).toEqual([]);
  });
  it("searches rendered inline Markdown without changing annotation spans or HTML", () => {
    const { container } = render(<div data-msg-idx="0"><p>old <strong>nee<span data-annotation-id="7">dle</span></strong></p><p>{'<img src=x>'}</p></div>);
    const annotation = container.querySelector('[data-annotation-id="7"]');
    const html = container.innerHTML;
    const matches = findRenderedText(container, "needle");
    expect(matches[0].range.toString()).toBe("needle");
    expect(container.innerHTML).toBe(html);
    expect(container.querySelector('[data-annotation-id="7"]')).toBe(annotation);
    expect(findRenderedText(container, "<img")).toHaveLength(1);
    expect(container.querySelector("img")).toBeNull();
  });
  it("keeps real reading annotations intact across find paint/cleanup and annotation redraw", () => {
    const { container } = render(<div data-msg-idx="0"><p>old needle text</p></div>);
    const paragraph = container.querySelector("p")!;
    applyHighlights(paragraph, [{ id: 7, start: 4, end: 10, type: "highlight", color: "yellow" }]);
    const annotation = paragraph.querySelector('mark[data-anno-id="7"]');
    const html = paragraph.innerHTML;
    const clear = paintFindRanges("test-find", findRenderedText(container, "needle"), 0);
    expect(paragraph.innerHTML).toBe(html);
    clear();
    expect(paragraph.querySelector('mark[data-anno-id="7"]')).toBe(annotation);
    applyHighlights(paragraph, [{ id: 7, start: 4, end: 10, type: "highlight", color: "yellow" }]);
    expect(findRenderedText(container, "needle")[0].range.toString()).toBe("needle");
  });
  it("loads the full prefix, counts individual occurrences, wraps and retains query after Escape", async () => {
    render(<Harness />); open();
    fireEvent.change(screen.getByLabelText("查找对话内容"), { target: { value: "needle" } });
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1 / 3"));
    expect(document.querySelectorAll("[data-msg-idx]")).toHaveLength(40);
    expect([...highlights.entries()].find(([name]) => name.endsWith("-active"))?.[1].ranges[0].toString()).toBe("Needle");
    fireEvent.click(screen.getByLabelText("下一个匹配"));
    expect(screen.getByRole("status")).toHaveTextContent("2 / 3");
    fireEvent.keyDown(screen.getByLabelText("查找对话内容"), { key: "Enter" });
    expect(screen.getByRole("status")).toHaveTextContent("3 / 3");
    fireEvent.click(screen.getByLabelText("下一个匹配"));
    expect(screen.getByRole("status")).toHaveTextContent("1 / 3");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("search")).toBeNull();
    open(true);
    expect(screen.getByLabelText("查找对话内容")).toHaveValue("needle");
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1 / 3"));
    fireEvent.click(screen.getByText("stream"));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1 / 4"));
  });
  it("does not intercept inactive routes or focused sidebar inputs", () => {
    const { rerender } = render(<Harness enabled={false} />); open();
    expect(screen.queryByRole("search")).toBeNull();
    rerender(<Harness />); screen.getByLabelText("sidebar").focus(); open();
    expect(screen.queryByRole("search")).toBeNull();
  });
  it("closes on session transitions and suppresses stale completion status", async () => {
    let resolve!: () => void;
    const pending = new Promise<void>(r => { resolve = r; });
    const { rerender } = render(<Harness load={() => pending} />); open();
    fireEvent.change(screen.getByLabelText("查找对话内容"), { target: { value: "needle" } });
    rerender(<Harness sid="b" />);
    expect(screen.queryByRole("search")).toBeNull();
    await act(async () => resolve());
    expect(screen.queryByRole("search")).toBeNull();
  });
  it("shows retry instead of presenting a partial count as complete", async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(undefined);
    render(<Harness load={load} />); open();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("完整历史加载失败"));
    fireEvent.click(screen.getByText("重试"));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(load).toHaveBeenCalledTimes(2);
  });
  it("preserves an optimistic tail without a persisted anchor, even for identical old history", () => {
    const optimistic: { id?: number; role: string; content: string } = { role: "user", content: "same" };
    const old = { id: 1, role: "user", content: "same" };
    expect(mergeFindHistory([optimistic], [old])).toEqual([old, optimistic]);
    expect(mergeFindHistory([optimistic, optimistic], [old])).toEqual([old, optimistic, optimistic]);
    expect(mergeFindHistory([optimistic], [])).toEqual([optimistic]);
  });
  it("only newly persisted tail users claim optimistic occurrences, not unloaded old repeats", () => {
    const old = { id: 1, role: "user", content: "same" };
    const anchor = m(40, "loaded reply");
    const optimistic = { role: "user", content: "same" };
    const newlySaved = { id: 41, role: "user", content: "same" };
    expect(mergeFindHistory([anchor, optimistic], [old, anchor])).toEqual([old, anchor, optimistic]);
    expect(mergeFindHistory([anchor, optimistic], [old, anchor, newlySaved])).toEqual([old, anchor, newlySaved]);
    expect(mergeFindHistory([anchor, optimistic, optimistic], [old, anchor, newlySaved]))
      .toEqual([old, anchor, newlySaved, optimistic]);
    // Existing persisted users consume their own identities, never local-tail quotas.
    expect(mergeFindHistory([newlySaved, anchor, optimistic], [old, anchor, newlySaved]))
      .toEqual([old, anchor, newlySaved, optimistic]);
  });
  it("does not match across paragraphs, line breaks or excluded subtrees, but preserves inline matches", () => {
    const { container } = render(<div data-msg-idx="0">
      <p>foo</p><p>bar</p>
      <p>nee<button>excluded</button>dle</p>
      <p>nee<span hidden>hidden</span>dle</p>
      <p>nee<span data-find-ignore>ignored</span>dle</p>
      <p>nee<br />dle</p>
      <p>nee<strong>dle</strong></p>
      <p>nee<a href="https://example.com"><mark data-anno-id="7">dle</mark></a></p>
    </div>);
    expect(findRenderedText(container, "foobar")).toEqual([]);
    const matches = findRenderedText(container, "needle");
    expect(matches).toHaveLength(2);
    expect(matches.map(match => match.range.toString())).toEqual(["needle", "needle"]);
    expect(findRenderedText(container, "excluded")).toEqual([]);
  });
  it("keeps full prefix when resume replaces the base without reviving old placeholders", () => {
    const next = [m(39, "base"), { id: "tmp:new", role: "assistant", content: "" }];
    const previous = [m(1, "old"), m(39, "base"), { id: "tmp:old", role: "assistant", content: "stale" }];
    expect(keepFindPrefix(next, previous)).toEqual([m(1, "old"), ...next]);
  });
  it("preserves streaming tail and existing IDs when merging full history", () => {
    const live = [m(39, "live"), { id: "tmp:x", role: "assistant", content: "new tokens" }];
    expect(mergeFindHistory(live, [m(1, "old"), m(39, "stale")])).toEqual([m(1, "old"), ...live]);
  });
});
