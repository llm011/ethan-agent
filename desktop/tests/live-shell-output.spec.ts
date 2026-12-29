import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { consumeStream as consumeDesktop, type ConsumeStreamActions } from "../src/components/chat/use-chat-stream";
import { consumeStream as consumeWeb } from "../../web/components/chat/use-chat-stream";
import type { Message } from "@ethan/shared/chat/types";
import type { StreamChunk } from "../src/lib/api-chat";
import { streamResume } from "@/lib/api-chat";

vi.mock("@/lib/api-chat", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api-chat")>(),
  streamResume: vi.fn(async () => null),
}));
vi.mock("@/lib/api-sessions", () => ({ fetchSessionPage: vi.fn(async () => ({ messages: [] })) }));
vi.mock("@/components/chat/chat-helpers", () => ({ mapDetailMessages: (detail: { messages: Message[] }) => detail.messages }));

let frameCallbacks: Array<() => void>;
let timerCallbacks: Array<() => void>;
beforeEach(() => {
  vi.mocked(streamResume).mockReset().mockResolvedValue(null);
  frameCallbacks = []; timerCallbacks = [];
  vi.stubGlobal("requestAnimationFrame", (cb: () => void) => frameCallbacks.push(cb));
  vi.stubGlobal("cancelAnimationFrame", vi.fn());
  vi.spyOn(globalThis, "setTimeout").mockImplementation(((cb: () => void) => timerCallbacks.push(cb)) as typeof setTimeout);
  vi.spyOn(globalThis, "clearTimeout").mockImplementation(() => {});
  vi.spyOn(document, "hasFocus").mockReturnValue(true);
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function harness(deferred = false) {
  let messages: Message[] = [];
  const queued: Array<React.SetStateAction<Message[]>> = [];
  const apply = (next: React.SetStateAction<Message[]>) => { messages = typeof next === "function" ? next(messages) : next; };
  const noop = () => {};
  const actions: ConsumeStreamActions = {
    setMessages: next => { if (deferred) queued.push(next); else apply(next); },
    setConsentRequest: noop, setCleanupConfirm: noop, setAskUserRequest: noop, setWaitForUserRequest: noop,
    setBgPolling: noop, setSessionTitle: noop, setKernelSessionId: noop, setKernelKind: noop,
    setSessionUsage: noop, setStopping: noop, setStreaming: noop, setPendingInjected: noop,
    activeSession: "fixture-session", isSessionActive: () => true,
  };
  return { actions, queued, messages: () => messages };
}
const user: Message = { id: 1, role: "user", content: "install something" };
const start: StreamChunk = { tool: "shell", state: "start", id: "call-1", args: "command=npm install" };
const doneEvent: StreamChunk = { done: true, message_id: 42, usage: { input: 1, output: 2 } };
/** 把挂起的 rAF/定时器全部执行掉，让排队的快照落到 messages 上。 */
function flushFrames() {
  for (let i = 0; i < 8 && (frameCallbacks.length || timerCallbacks.length); i++) {
    const frames = frameCallbacks; frameCallbacks = [];
    const timers = timerCallbacks; timerCallbacks = [];
    frames.forEach(cb => cb());
    timers.forEach(cb => cb());
  }
}
const liveText = (messages: Message[]) =>
  messages.find(m => m.role === "assistant")?.toolSteps?.[0]?.liveOutput?.text;

for (const [name, consume] of [["Desktop", consumeDesktop], ["Web", consumeWeb]] as const) {
  describe(`${name} live shell output`, () => {
    it("appends deltas while running and clears them once the tool is done", async () => {
      const h = harness();
      let release!: () => void;
      const gate = new Promise<void>(r => { release = r; });
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "downloading a\n", id: "call-1" };
        yield { tool_output: true, output: "downloading b\n", id: "call-1" };
        await gate; // 命令还在跑：此时检查运行中的输出
        yield { tool_output_end: true, id: "call-1" };
        yield { tool: "shell", state: "done", id: "call-1", result_preview: "added 2 packages", result_detail: "added 2 packages" };
        yield doneEvent;
      }
      const run = consume(events(), [user], h.actions, false);
      await vi.waitFor(() => { flushFrames(); expect(liveText(h.messages())).toBe("downloading a\ndownloading b\n"); });
      expect(h.messages().find(m => m.role === "assistant")?.toolSteps?.[0]?.state).toBe("running");
      release();
      await run;
      flushFrames();
      const step = h.messages().find(m => m.role === "assistant")?.toolSteps?.[0];
      expect(step?.state).toBe("done");
      expect(step?.liveOutput).toBeUndefined();
    });

    it("marks the step cancelled and clears live output when the user cancels the tool", async () => {
      // 后端对「单独取消工具」下发 state="cancelled"；漏处理会让这一步永远 running。
      const h = harness();
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "half done\n", id: "call-1" };
        yield { tool_output_end: true, id: "call-1" };
        yield { tool: "shell", state: "cancelled", id: "call-1", result_preview: "用户已取消此工具调用。" };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      const step = h.messages().find(m => m.role === "assistant")?.toolSteps?.[0];
      expect(step?.state).toBe("cancelled");
      expect(step?.liveOutput).toBeUndefined();
    });

    it("replaces the full text on a reconnect snapshot instead of appending", async () => {
      const h = harness();
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "old partial", id: "call-1" };
        yield { tool_output_snapshot: true, output: "complete snapshot\nline 2\n", id: "call-1", dropped_chars: 500 };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      const step = h.messages().find(m => m.role === "assistant")?.toolSteps?.[0];
      expect(step?.liveOutput?.text).toBe("complete snapshot\nline 2\n");
      expect(step?.liveOutput?.droppedChars).toBe(500);
    });

    it("treats an empty snapshot as authoritative", async () => {
      const h = harness();
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "stale", id: "call-1" };
        yield { tool_output_snapshot: true, output: "", id: "call-1" };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      expect(liveText(h.messages())).toBe("");
    });

    it("ignores output for an unknown or already-finished tool call", async () => {
      const h = harness();
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "stray", id: "other-call" };
        yield { tool: "shell", state: "done", id: "call-1", result_preview: "ok" };
        yield { tool_output: true, output: "too late", id: "call-1" };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      expect(h.messages().find(m => m.role === "assistant")?.toolSteps?.[0]?.liveOutput).toBeUndefined();
    });

    it("keeps concurrent tool outputs separate", async () => {
      const h = harness();
      async function* events(): AsyncGenerator<StreamChunk> {
        yield { tool: "shell", state: "start", id: "A", args: "command=a" };
        yield { tool: "shell", state: "start", id: "B", args: "command=b" };
        yield { tool_output: true, output: "from A\n", id: "A" };
        yield { tool_output: true, output: "from B\n", id: "B" };
        yield { tool_output: true, output: "more A\n", id: "A" };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      const steps = h.messages().find(m => m.role === "assistant")?.toolSteps ?? [];
      expect(steps.map(s => s.liveOutput?.text)).toEqual(["from A\nmore A\n", "from B\n"]);
    });

    it("caps the retained text on the client", async () => {
      const h = harness();
      const big = "x".repeat(50_000);
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: big, id: "call-1" };
        yield { tool_output: true, output: big, id: "call-1" };
        yield doneEvent;
      }
      await consume(events(), [user], h.actions, false);
      flushFrames();
      expect(liveText(h.messages())?.length).toBe(80_000);
    });

    it("does not let a later delta change an already-queued render", async () => {
      // React 可能延迟执行 updater：排队的快照必须是事件时刻的内容，
      // 不能因为后续又收到输出而跟着变。
      const h = harness(true);
      let release!: () => void;
      const gate = new Promise<void>(r => { release = r; });
      async function* events(): AsyncGenerator<StreamChunk> {
        yield start;
        yield { tool_output: true, output: "first\n", id: "call-1" };
        await gate;
        yield { tool_output: true, output: "second\n", id: "call-1" };
        yield doneEvent;
      }
      const run = consume(events(), [user], h.actions, false);
      const evalWith = (next: React.SetStateAction<Message[]>) => (typeof next === "function" ? next([]) : next);
      // 等到「带着 first 入队」的那次更新出现（前面的更新是占位气泡/start，没有输出）
      let withFirst: React.SetStateAction<Message[]> | undefined;
      await vi.waitFor(() => {
        flushFrames(); // rAF/定时器被 mock 成排队，需要手动驱动才会产生 setMessages
        withFirst = h.queued.find(next => liveText(evalWith(next)) === "first\n");
        expect(withFirst).toBeDefined();
      });
      release();
      await run;
      expect(liveText(evalWith(withFirst!))).toBe("first\n");
      const last = h.queued.map(next => liveText(evalWith(next))).filter(t => t !== undefined).pop();
      expect(last).toBe("first\nsecond\n");
    });
  });
}
