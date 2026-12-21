import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  fetchUserIdentity: vi.fn().mockResolvedValue({ user_id: "", display_name: "", avatar_url: "" }),
  fetchMessageIntermediate: vi.fn().mockResolvedValue(""),
  fetchToolRaw: vi.fn().mockResolvedValue({}),
}));

import { consumeStream as desktopConsumeStream } from "@/components/chat/use-chat-stream";
import { consumeStream as webConsumeStream } from "../../../web/components/chat/use-chat-stream";
import type { Message } from "@ethan/shared/chat/types";
import type { StreamChunk } from "@/lib/api";

async function* streamOf(chunks: StreamChunk[]): AsyncGenerator<StreamChunk> {
  for (const chunk of chunks) yield chunk;
}

function makeActions(activeSession: string | null = "s1", isActive = true) {
  let messages: Message[] = [];
  const setSessionTitle = vi.fn();
  const setStreaming = vi.fn();
  const actions = {
    setMessages: ((next: React.SetStateAction<Message[]>) => {
      messages = typeof next === "function" ? next(messages) : next;
    }) as React.Dispatch<React.SetStateAction<Message[]>>,
    setConsentRequest: vi.fn(),
    setCleanupConfirm: vi.fn(),
    setAskUserRequest: vi.fn(),
    setWaitForUserRequest: vi.fn(),
    setBgPolling: vi.fn(),
    setSessionTitle,
    setKernelSessionId: vi.fn(),
    setKernelKind: vi.fn(),
    setSessionUsage: vi.fn(),
    setStopping: vi.fn(),
    setStreaming,
    setPendingInjected: vi.fn(),
    activeSession,
    isSessionActive: () => isActive,
  };
  return { actions, setSessionTitle, getMessages: () => messages };
}

afterEach(() => {
  vi.restoreAllMocks();
});

for (const [name, consumeStream] of [
  ["Desktop", desktopConsumeStream],
  ["Web", webConsumeStream],
] as const) {
  describe(`${name} 标题实时更新`, () => {
    it("独立的 title 事件在 done 之前就更新标题并广播侧栏事件", async () => {
      const { actions, setSessionTitle } = makeActions();
      const events: Array<{ sessionId: string; title: string }> = [];
      const listener = (e: Event) => {
        events.push((e as CustomEvent).detail);
      };
      window.addEventListener("session:title-updated", listener);
      try {
        await consumeStream(
          streamOf([
            { title: "早生成的标题" },
            { content: "正文" },
            { done: true, message_id: 2, usage: { input: 1, output: 2, cache: 0 } },
          ]),
          [{ id: 1, role: "user", content: "帮我分析一下这个问题", created_at: 1 }],
          actions,
        );
      } finally {
        window.removeEventListener("session:title-updated", listener);
      }
      expect(setSessionTitle).toHaveBeenCalledWith("早生成的标题");
      expect(events).toContainEqual({ sessionId: "s1", title: "早生成的标题" });
    });

    it("done 事件里的 title 仍会更新标题（兼容收尾才产生标题的路径）", async () => {
      const { actions, setSessionTitle } = makeActions();
      const events: Array<{ sessionId: string; title: string }> = [];
      const listener = (e: Event) => events.push((e as CustomEvent).detail);
      window.addEventListener("session:title-updated", listener);
      try {
        await consumeStream(
          streamOf([
            { content: "正文" },
            { done: true, message_id: 2, usage: { input: 1, output: 2, cache: 0 }, title: "收尾标题" },
          ]),
          [{ id: 1, role: "user", content: "帮我分析一下这个问题", created_at: 1 }],
          actions,
        );
      } finally {
        window.removeEventListener("session:title-updated", listener);
      }
      expect(setSessionTitle).toHaveBeenCalledWith("收尾标题");
      expect(events).toContainEqual({ sessionId: "s1", title: "收尾标题" });
    });

    it("切到别的会话后仍是当前会话时只改标题栏；侧栏广播按原会话 id 发出", async () => {
      const { actions, setSessionTitle } = makeActions("s1", false);
      const events: Array<{ sessionId: string; title: string }> = [];
      const listener = (e: Event) => events.push((e as CustomEvent).detail);
      window.addEventListener("session:title-updated", listener);
      try {
        await consumeStream(
          streamOf([{ title: "旧会话标题" }]),
          [{ id: 1, role: "user", content: "问题", created_at: 1 }],
          actions,
        );
      } finally {
        window.removeEventListener("session:title-updated", listener);
      }
      // 非当前会话：不覆盖当前显示的标题栏，但侧栏按 sessionId 定位必须收到
      expect(setSessionTitle).not.toHaveBeenCalled();
      expect(events).toContainEqual({ sessionId: "s1", title: "旧会话标题" });
    });
  });
}
