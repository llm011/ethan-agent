"use client";

import { useEffect, useRef, useState, type RefObject } from "react";

import { createContext, useContext, useId } from "react";
import { findRenderedText, paintFindRanges, type RenderedFindMatch } from "./find-dom";
import { Input } from "../ui/input";
export { literalMatches } from "./find-dom";
export const ConversationFindContext = createContext(false);
export const useConversationFindActive = () => useContext(ConversationFindContext);
export type FindMatch = RenderedFindMatch;

export interface ConversationFindState {
  open: boolean;
  query: string;
  matches: FindMatch[];
  index: number;
  loading: boolean;
  error: string;
  setQuery: (query: string) => void;
  move: (delta: number) => void;
  close: () => void;
  retry: () => void;
  inputRef: RefObject<HTMLInputElement | null>;
  setMatches: (matches: FindMatch[]) => void;
}

export function useConversationFind({ sessionKey, messages, enabled, rootRef, loadHistory }: {
  sessionKey: string | null;
  messages: { content: string }[];
  enabled: boolean;
  rootRef: RefObject<HTMLDivElement | null>;
  loadHistory: (signal: AbortSignal) => Promise<void>;
}): ConversationFindState {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [renderedMatches, setMatches] = useState<FindMatch[]>([]);
  const [index, setIndex] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const latest = useRef(loadHistory);
  latest.current = loadHistory;
  const sessionRef = useRef(sessionKey);
  // Suppress old results in the very first render after a route transition.
  const changed = sessionRef.current !== sessionKey;
  const matches = !open || changed ? [] : renderedMatches;
  const safeIndex = matches.length ? Math.min(index, matches.length - 1) : 0;

  useEffect(() => {
    sessionRef.current = sessionKey;
    setOpen(false);
    setIndex(0);
    setMatches([]);
    setError("");
    setLoading(false);
  }, [sessionKey]);

  useEffect(() => {
    if (!open || !enabled) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    latest.current(controller.signal).catch(() => {
      if (!controller.signal.aborted) setError("完整历史加载失败，请重试（当前仅搜索已加载消息）");
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [open, enabled, sessionKey, attempt]);

  useEffect(() => {
    if (!enabled) return;
    const handler = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "f") {
        const focused = document.activeElement;
        // Do not take shortcuts from sidebars, preview panels or modal dialogs.
        if (focused && focused !== document.body && !rootRef.current?.contains(focused)) return;
        if (focused?.closest('[role="dialog"], [aria-modal="true"]')) return;
        e.preventDefault();
        setOpen(true);
        requestAnimationFrame(() => { inputRef.current?.focus(); inputRef.current?.select(); });
      } else if (e.key === "Escape" && open) {
        e.preventDefault();
        setOpen(false);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [enabled, open, rootRef]);

  return {
    open: open && enabled && !changed, query, matches, index: safeIndex, loading, error, inputRef, setMatches,
    setQuery: value => { setQuery(value); setIndex(0); },
    move: delta => setIndex(matches.length ? (safeIndex + delta + matches.length) % matches.length : 0),
    close: () => setOpen(false), retry: () => setAttempt(v => v + 1),
  };
}

export function ConversationFindBox({ find }: { find: ConversationFindState }) {
  if (!find.open) return null;
  return <div role="search" aria-label="查找当前对话" className="border-b bg-background px-4 py-2">
    <div className="flex items-center gap-2 max-w-3xl mx-auto">
      <Input ref={find.inputRef} aria-label="查找对话内容" placeholder="查找当前对话…" value={find.query}
        onChange={e => find.setQuery(e.target.value)}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); find.move(e.shiftKey ? -1 : 1); }
        }} className="h-auto min-w-0 flex-1 rounded border bg-background px-2 py-1 text-sm" />
      <span role="status" className="text-xs text-muted-foreground whitespace-nowrap">
        {find.loading ? "加载完整历史…" : `${find.matches.length ? find.index + 1 : 0} / ${find.matches.length}`}
      </span>
      <button type="button" aria-label="上一个匹配" disabled={!find.matches.length || find.loading} onClick={() => find.move(-1)}>↑</button>
      <button type="button" aria-label="下一个匹配" disabled={!find.matches.length || find.loading} onClick={() => find.move(1)}>↓</button>
      <button type="button" aria-label="关闭查找" onClick={find.close}>×</button>
    </div>
    {find.error && <div role="alert" className="text-xs text-destructive max-w-3xl mx-auto">{find.error} <button onClick={find.retry}>重试</button></div>}
  </div>;
}

/** Observe streamed Markdown, expanded actions and cards, not just message.content. */
export function useRenderedConversationFind(rootRef: RefObject<HTMLDivElement | null>, find?: ConversationFindState) {
  const id = useId();
  const name = useRef(`ethan-find-${id.replace(/[^a-zA-Z0-9_-]/g, "")}`);
  useEffect(() => {
    const root = rootRef.current;
    if (!root || !find?.open) return;
    let frame: number | undefined;
    const scan = () => {
      frame = undefined;
      const next = findRenderedText(root, find.query);
      find.setMatches(next);
    };
    const schedule = () => {
      if (frame === undefined) frame = requestAnimationFrame(scan);
    };
    schedule();
    const observer = new MutationObserver(schedule);
    observer.observe(root, { childList: true, subtree: true, characterData: true, attributes: true });
    return () => { observer.disconnect(); if (frame !== undefined) cancelAnimationFrame(frame); };
  }, [find?.open, find?.query, rootRef]);
  useEffect(() => {
    if (!find?.open) return;
    return paintFindRanges(name.current, find.matches, find.index);
  }, [find?.open, find?.matches, find?.index]);
  return `::highlight(${name.current}) { background: #fde047; color: #111827; }
::highlight(${name.current}-active) { background: #fb923c; color: #111827; }`;
}
