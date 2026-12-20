import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import { MessageBubble as DesktopBubble } from "@/components/chat/message-bubble";
import { MessageBubble as WebBubble } from "../../../web/components/chat/message-bubble";
import { consumeStream as desktopConsumeStream } from "@/components/chat/use-chat-stream";
import { consumeStream as webConsumeStream } from "../../../web/components/chat/use-chat-stream";
import type { Message } from "@ethan/shared/chat/types";
import type { StreamChunk } from "@/lib/api";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchUserIdentity: vi.fn().mockResolvedValue({ user_id: "", display_name: "", avatar_url: "" }),
    fetchMessageIntermediate: vi.fn().mockResolvedValue(""),
    fetchToolRaw: vi.fn().mockResolvedValue({}),
  };
});

vi.mock("@/components/preview-panel/preview-context", () => ({
  usePreview: () => ({ open: vi.fn() }),
}));

const imageCard = {
  type: "image",
  title: "shot.png",
  url: "assets/images/shot.png",
  local_path: "",
  source: "file_read",
  page_url: "",
  width: null,
  height: null,
  size_kb: 12,
};

async function* streamOf(chunks: StreamChunk[]): AsyncGenerator<StreamChunk> {
  for (const chunk of chunks) yield chunk;
}

function makeActions() {
  let messages: Message[] = [];
  const actions = {
    setMessages: ((next: React.SetStateAction<Message[]>) => {
      messages = typeof next === "function" ? next(messages) : next;
    }) as React.Dispatch<React.SetStateAction<Message[]>>,
    setConsentRequest: vi.fn(),
    setCleanupConfirm: vi.fn(),
    setAskUserRequest: vi.fn(),
    setWaitForUserRequest: vi.fn(),
    setBgPolling: vi.fn(),
    setSessionTitle: vi.fn(),
    setKernelSessionId: vi.fn(),
    setKernelKind: vi.fn(),
    setSessionUsage: vi.fn(),
    setStopping: vi.fn(),
    setStreaming: vi.fn(),
    setPendingInjected: vi.fn(),
    activeSession: "s1",
    isSessionActive: () => true,
  };
  return { actions, getMessages: () => messages };
}

for (const [name, consumeStream] of [["Desktop", desktopConsumeStream], ["Web", webConsumeStream]] as const) {
  describe(`${name} 图片卡片流式处理`, () => {
    it("工具产出的图片卡片放进消息 cards，不写入过程记录文字", async () => {
      const { actions, getMessages } = makeActions();
      const userMsg: Message = { id: 1, role: "user", content: "看看截图", created_at: 1700000000 };
      await consumeStream(
        streamOf([
          { tool: "file_read", state: "start", id: "t1" },
          { tool: "file_read", state: "done", id: "t1", cards: [imageCard], result_preview: "📷 已读取图片" },
          { content: "这是结果" },
          { done: true, message_id: 2, usage: { input: 1, output: 2, cache: 0 } },
        ]),
        [userMsg],
        actions,
      );
      const assistant = getMessages().find((m) => m.role === "assistant");
      expect(assistant?.cards).toHaveLength(1);
      expect(assistant?.cards?.[0]).toMatchObject({ type: "image", title: "shot.png" });
      expect(assistant?.intermediateOutput ?? "").not.toContain("🖼️");
      expect(assistant?.intermediateOutput ?? "").not.toContain("了图片");
    });

    it("流式工具完成后卡片已即时写入消息，不必等 done", async () => {
      let messages: Message[] = [];
      const streamedWithCards: number[] = [];
      let callIndex = 0;
      const actions = {
        ...makeActions().actions,
        setMessages: ((next: React.SetStateAction<Message[]>) => {
          const issue = callIndex++;
          messages = typeof next === "function" ? next(messages) : next;
          if (messages.some((m) => m.role === "assistant" && m.cards?.length)) {
            streamedWithCards.push(issue);
          }
        }) as React.Dispatch<React.SetStateAction<Message[]>>,
      };
      const userMsg: Message = { id: 1, role: "user", content: "看看截图", created_at: 1700000000 };
      await consumeStream(
        streamOf([
          { tool: "file_read", state: "start", id: "t1" },
          {
            tool: "file_read",
            state: "done",
            id: "t1",
            cards: [imageCard],
            result_preview: "📷 已读取图片",
          },
        ]),
        [userMsg],
        actions,
      );
      // 占位创建(0)、工具 start(1)、工具 done(2) 时卡片就已写入，随后才是定稿(3)
      expect(callIndex).toBeGreaterThanOrEqual(3);
      expect(streamedWithCards).toContain(2);
      expect(messages.find((m) => m.role === "assistant")?.cards).toHaveLength(1);
    });
  });
}

for (const [name, Bubble] of [["Desktop", DesktopBubble], ["Web", WebBubble]] as const) {
  describe(`${name} 图片卡片位置`, () => {
    it("图片缩略图在过程记录之后、时间/用量行之前", () => {
      const msg = {
        id: 9,
        role: "assistant",
        content: "结果正文",
        intermediateOutput: "过程说明",
        cards: [imageCard],
        created_at: 1700000000,
        usage: { input: 10, output: 20, cache: 0 },
      } as unknown as Message;
      const { container } = render(<Bubble msg={msg} isStreaming={false} isLast />);
      const process = container.querySelector(".process-record");
      expect(process).toBeTruthy();
      const img = container.querySelector('img[src*="assets/images/shot.png"]');
      expect(img).toBeTruthy();
      const metaRow = Array.from(container.querySelectorAll("div")).find(
        (el) => el.className.includes("tabular-nums") && el.textContent?.match(/2023-11-1/),
      );
      expect(metaRow).toBeTruthy();
      // 图片在过程记录之后
      expect(process!.compareDocumentPosition(img!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      // 图片在时间/用量行之前
      expect(img!.compareDocumentPosition(metaRow!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      // 不在过程记录内部
      expect(process!.contains(img!)).toBe(false);
    });
  });
}
