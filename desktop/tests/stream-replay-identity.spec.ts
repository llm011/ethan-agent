import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { consumeStream as consumeDesktop, type ConsumeStreamActions } from "../src/components/chat/use-chat-stream";
import { consumeStream as consumeWeb } from "../../web/components/chat/use-chat-stream";
import type { Message } from "@ethan/shared/chat/types";
import type { StreamChunk } from "../src/lib/api-chat";
import { updateStreamMessage } from "@ethan/shared/chat/stream-message";
import { streamResume } from "@/lib/api-chat";

vi.mock("@/lib/api-chat", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api-chat")>(),
  streamResume: vi.fn(async () => null),
}));
vi.mock("@/lib/api-sessions", () => ({ fetchSessionPage: vi.fn(async () => ({ messages: [
  { id: 1, role: "user", content: "hi" }, { id: 42, role: "assistant", content: "main" },
] })) }));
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
  const setSessionTitle = vi.fn();
  const setSessionUsage = vi.fn();
  const setBgPolling = vi.fn();
  const setStopping = vi.fn();
  const setStreaming = vi.fn();
  const apply = (next: React.SetStateAction<Message[]>) => { messages = typeof next === "function" ? next(messages) : next; };
  const noop = () => {};
  const actions: ConsumeStreamActions = {
    setMessages: next => { if (deferred) queued.push(next); else apply(next); },
    setConsentRequest: noop, setCleanupConfirm: noop, setAskUserRequest: noop, setWaitForUserRequest: noop,
    setBgPolling, setSessionTitle, setKernelSessionId: noop, setKernelKind: noop,
    setSessionUsage, setStopping, setStreaming, setPendingInjected: noop,
    activeSession: "fixture-session", isSessionActive: () => true,
  };
  return { actions, messages: () => messages, setSessionTitle, setSessionUsage, setBgPolling, setStopping, setStreaming,
    showMessages: (next: Message[]) => { messages = next; },
    drainOne: () => { if (queued.length) apply(queued.shift()!); },
    drain: () => { while (queued.length) apply(queued.shift()!); } };
}
const user: Message = { id: 1, role: "user", content: "hi" };
async function* chunks(events: StreamChunk[]) { yield* events; }
function gate() {
  let open!: () => void;
  const wait = new Promise<void>(resolve => { open = resolve; });
  return { open, wait };
}

describe("pure stream identity updater", () => {
  it("is repeatable without mutating input and preserves unrelated identities", () => {
    const persisted: Message = Object.freeze({ id: 42, role: "assistant", content: "saved", created_at: 123 });
    const owned: Message = Object.freeze({ id: "tmp:owned", role: "assistant", content: "live", created_at: 999 });
    const other: Message = Object.freeze({ id: 43, role: "assistant", content: "live" });
    const input = Object.freeze([persisted, owned, other]) as unknown as Message[];
    const update = (previous: Message | undefined): Message => ({ ...previous!, content: "final" });
    const first = updateStreamMessage(input, "tmp:owned", 42, update);
    expect(updateStreamMessage(input, "tmp:owned", 42, update)).toEqual(first);
    expect(updateStreamMessage(first, "tmp:owned", 42, update)).toEqual(first);
    expect(first.map(m => m.id)).toEqual([42, 43]);
    expect(first[0].created_at).toBe(123);
    expect(first[1]).toBe(other);
    expect(input).toEqual([persisted, owned, other]);
  });
});

for (const [name, consume] of [["Desktop", consumeDesktop], ["Web", consumeWeb]] as const) {
  describe(`${name} actual consumeStream replay identity`, () => {
    it.each([true, false])("isolates a superseded stream after A → B → A (aborted=%s)", async (abortOld) => {
      const h = harness(true);
      const oldController = new AbortController();
      const newController = new AbortController();
      let activeSession = "A";
      let owner = oldController;
      const actionsFor = (controller: AbortController): ConsumeStreamActions => ({
        ...h.actions,
        activeSession: "A",
        isSessionActive: () => activeSession === "A",
        isStreamOwner: () => owner === controller,
      });
      const oldReady = gate();
      const deliverLate = gate();
      async function* oldEvents(): AsyncGenerator<StreamChunk> {
        yield { heartbeat: true, elapsed: 5 }; // Queues a React updater.
        yield { content: "old partial" }; // Queues an animation frame.
        oldReady.open();
        await deliverLate.wait; // Deliberately ignores abort like an already-buffered SSE event.
        yield { content: "late old text", title: "old title", done: true, message_id: 99,
          usage: { input: 99, output: 99 } };
      }
      const oldRun = consume(oldEvents(), [user], actionsFor(oldController), false, oldController.signal);
      await oldReady.wait;
      expect(frameCallbacks).toHaveLength(1);
      const oldFrame = frameCallbacks[0];

      activeSession = "B";
      if (abortOld) oldController.abort();
      h.showMessages([{ id: 2, role: "user", content: "session B" }]);
      activeSession = "A";
      owner = newController;
      const reopened = [{ ...user, content: "reloaded A" }];
      h.showMessages(reopened);
      h.drain(); // The session ID matches again when React evaluates the old updates.
      expect(h.messages()).toBe(reopened);

      const newReady = gate();
      const finishNew = gate();
      async function* newEvents(): AsyncGenerator<StreamChunk> {
        yield { content: "current answer" };
        yield { heartbeat: true, elapsed: 1 };
        yield { background_polling: true, polling_message: "current polling" };
        yield { title: "current title" };
        newReady.open();
        await finishNew.wait;
        yield { done: true, message_id: 42, usage: { input: 1, output: 2 } };
      }
      h.actions.setStreaming(true); // The view marks the replacement stream active before consuming it.
      const newRun = consume(newEvents(), reopened, actionsFor(newController), false, newController.signal);
      await newReady.wait;
      h.drain();
      const currentView = h.messages();
      expect(currentView.filter(m => m.role === "assistant").map(m => m.content)).toEqual(["current answer"]);

      oldFrame(); // Deliver before old teardown, so a settled flag alone cannot suppress it.
      h.drain();
      expect(h.messages()).toBe(currentView);

      deliverLate.open();
      await oldRun;
      h.drain();
      expect(h.messages()).toBe(currentView);
      expect(h.setSessionTitle.mock.calls).toEqual([["current title"]]);
      expect(h.setSessionUsage).not.toHaveBeenCalled();
      expect(h.setBgPolling).toHaveBeenLastCalledWith("current polling");
      expect(h.setStopping).not.toHaveBeenCalled();
      expect(h.setStreaming.mock.calls).toEqual([[true]]);

      finishNew.open();
      await newRun;
      h.drain();
      const assistants = h.messages().filter(m => m.role === "assistant");
      expect(assistants).toHaveLength(1);
      expect(assistants[0]).toMatchObject({ id: 42, content: "current answer" });
      expect(h.setSessionUsage).toHaveBeenCalledTimes(1);
      expect(h.setBgPolling).toHaveBeenLastCalledWith(null);
      expect(h.setStopping).toHaveBeenCalledWith(false);
      expect(h.setStreaming.mock.calls).toEqual([[true], [false]]);
    });

    for (const deferred of [false, true]) {
      it(`coalesces main server ID and placeholder; preserves side and same-text older turn (deferred=${deferred})`, async () => {
        const older: Message = { id: 9, role: "assistant", content: "main" };
        const persisted: Message = { id: 42, role: "assistant", content: "main", model: "saved-model" };
        // Active-run load removes the last persisted side message, not the main row.
        const base = [older, user, persisted];
        const h = harness(deferred);
        await consume(chunks([
          { content: "main" }, { heartbeat: true, elapsed: 1 },
          { new_message: true, content: "side" },
          { done: true, message_id: 42, usage: { input: 1, output: 1 } },
        ]), base, h.actions);
        h.drain();
        expect(h.messages().filter(m => m.id === 42)).toHaveLength(1);
        expect(h.messages().filter(m => m.content === "main")).toHaveLength(2); // two real turns, not three
        expect(h.messages().find(m => m.id === 42)?.model).toBe("saved-model");
        expect(h.messages().filter(m => m.content === "side")).toHaveLength(1);
        expect(h.messages().some(m => typeof m.id === "string" && m.content === "main")).toBe(false);
        // Even an already-delivered callback must not overwrite finalized metadata.
        for (const cb of frameCallbacks) cb();
        h.drain();
        expect(h.messages().find(m => m.id === 42)?.usage?.input).toBe(1);
      });
    }
    it("queued card updater retains its event-time array", async () => {
      const h = harness(true);
      const card = (filename: string) => ({ type: "file", filename, path: filename, size_kb: 1, kind: "txt" });
      await consume(chunks([{ cards: [card("one")] }, { cards: [card("two")] }, { done: true }]), [user], h.actions);
      h.drainOne(); // initial placeholder
      h.drainOne(); // first cards event, not the later final state
      expect(h.messages().find(m => m.role === "assistant")?.cards?.map(c => "filename" in c ? c.filename : "")).toEqual(["one"]);
      h.drain();
      expect(h.messages().find(m => m.role === "assistant")?.cards).toHaveLength(2);
    });
    for (const reconnect of [false, true]) {
      it(`reads done identity without usage and preserves un-replayed server metadata (reconnect=${reconnect})`, async () => {
        const persisted: Message = { id: 42, role: "assistant", content: "main", created_at: 123,
          model: "saved-model", toolSteps: [{ tool: "saved", args: "", state: "done" }],
          usage: { input: 7, output: 8, cache: 9 }, ttft: 12, a2ui: [{ saved: true }],
          mcpApps: [{ uri: "ui://saved" }], matchedSkills: [{ name: "saved" }],
          cards: [{ type: "file", filename: "saved.txt", path: "saved.txt", size_kb: 1, kind: "txt" }],
        };
        const h = harness(true);
        const done = { done: true, message_id: 42 };
        async function* dropped() { throw new Error("SSE connection dropped"); }
        if (reconnect) vi.mocked(streamResume).mockResolvedValueOnce(chunks([done]));
        await consume(reconnect ? dropped() : chunks([done]), [user, persisted], h.actions);
        h.drain();
        expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
        const final = h.messages().find(m => m.id === 42)!;
        expect(final.content).toBe("main");
        expect(final.created_at).toBe(123);
        expect(final.toolSteps).toEqual(persisted.toolSteps);
        expect(final.usage).toEqual(persisted.usage);
        expect(final.ttft).toBe(12);
        expect(final.model).toBe("saved-model");
        expect(final.cards).toEqual(persisted.cards);
        expect(final.a2ui).toEqual(persisted.a2ui);
        expect(final.mcpApps).toEqual(persisted.mcpApps);
        expect(final.matchedSkills).toEqual(persisted.matchedSkills);
      });
    }
    it("renders a model event immediately even with cursor and run metadata", async () => {
      const h = harness();
      await consume(chunks([
        { event_id: 1, run_id: "run-1", model: "new-model" },
        { event_id: 2, run_id: "run-1", done: true, message_id: 42 },
      ]), [user], h.actions);
      expect(h.messages().find(m => m.id === 42)?.model).toBe("new-model");
    });
    it("applies a reconnected error to the partial assistant response", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "partial" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", error: "provider exploded" },
        // The terminal event must stop consumption even if the server keeps sending.
        { event_id: 3, run_id: "run-1", content: "must-not-appear", done: true, message_id: 99 },
      ]));
      const result = await consume(dropped(), [user], h.actions);
      const assistant = h.messages().find(m => m.role === "assistant")!;
      expect(assistant.content).toBe("partial");
      expect(assistant.error).toBe("provider exploded");
      expect(h.messages().some(m => m.id === 99)).toBe(false);
      if (name === "Desktop") expect(result.failed).toBe(true);
    });
    it("marks a reconnected stopped response without losing partial content", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "partial" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", stopped: true, usage: { input: 3, output: 4, cache: 5 } },
        { event_id: 3, run_id: "run-1", content: "must-not-appear", done: true, message_id: 99 },
      ]));
      const result = await consume(dropped(), [user], h.actions);
      const assistant = h.messages().find(m => m.role === "assistant")!;
      expect(assistant.content).toBe("partial\n\n_（已停止）_");
      expect(assistant.error).toBeUndefined();
      expect(assistant.usage).toEqual({ input: 3, output: 4, cache: 5 });
      expect(h.messages().some(m => m.id === 99)).toBe(false);
      if (name === "Desktop") expect(result.failed).toBe(false);
    });
    it("promotes a reconnected error using the terminal event's server identity and usage", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "partial" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", error: "watchdog interrupted", message_id: 42,
          model: "error-model", usage: { input: 3, output: 4, cache: 5 } },
      ]));
      await consume(dropped(), [user], h.actions);
      expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
      const assistant = h.messages().find(m => m.id === 42)!;
      expect(assistant).toMatchObject({
        content: "partial", error: "watchdog interrupted", model: "error-model",
        usage: { input: 3, output: 4, cache: 5 },
      });
      expect(h.messages().some(m => typeof m.id === "string" && m.id.startsWith("tmp:"))).toBe(false);
    });
    it("promotes a reconnected stopped response using its terminal message_id", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "partial" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", stopped: true, message_id: 42, model: "stopped-model" },
      ]));
      await consume(dropped(), [user], h.actions);
      expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
      expect(h.messages().find(m => m.id === 42)).toMatchObject({
        content: "partial\n\n_（已停止）_", model: "stopped-model",
      });
      expect(h.messages().some(m => typeof m.id === "string" && m.id.startsWith("tmp:"))).toBe(false);
    });
    it("keeps new tool start and done events received only after reconnect", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "before" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", tool: "read", id: "call-1", state: "start", args: "a.txt" },
        { event_id: 3, run_id: "run-1", tool: "read", id: "call-1", state: "done", duration_ms: 12,
          result_preview: "file contents", result_detail: "full contents" },
        { event_id: 4, run_id: "run-1", content: "after", done: true, message_id: 42 },
      ]));
      await consume(dropped(), [user], h.actions);
      const assistant = h.messages().find(m => m.id === 42)!;
      expect(assistant.toolSteps).toEqual([expect.objectContaining({
        tool: "read", id: "call-1", args: "a.txt", state: "done", duration_ms: 12,
        result_preview: "file contents", result_detail: "full contents",
      })]);
      expect(assistant.content).toBe("after");
    });
    it("renders a reconnected pure model event before the stream finishes", async () => {
      const h = harness();
      async function* dropped() { throw new Error("SSE connection dropped"); }
      let release!: () => void;
      const gate = new Promise<void>(resolve => { release = resolve; });
      async function* resumed() {
        yield { event_id: 1, run_id: "run-1", model: "resumed-model" };
        await gate;
        yield { event_id: 2, run_id: "run-1", done: true, message_id: 42 };
      }
      vi.mocked(streamResume).mockResolvedValueOnce(resumed());
      const pending = consume(dropped(), [user], h.actions);
      await vi.waitFor(() => {
        expect(h.messages().find(m => m.role === "assistant")?.model).toBe("resumed-model");
      });
      release();
      await pending;
    });
    it("keeps reconnected done metadata and heartbeat behavior aligned with the first stream", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 1, run_id: "run-1", content: "partial" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 2, run_id: "run-1", heartbeat: true, elapsed: 65 },
        { event_id: 3, run_id: "run-1", done: true, message_id: 42, model: "final-model",
          title: "resumed title", usage: { input: 7, output: 8, cache: 9 }, ttfb_ms: 11, total_ms: 22 },
      ]));
      await consume(dropped(), [user], h.actions);
      const assistant = h.messages().find(m => m.id === 42)!;
      expect(assistant.content).toBe("partial");
      expect(assistant.model).toBe("final-model");
      expect(assistant.usage).toEqual({ input: 7, output: 8, cache: 9 });
      expect(assistant.ttfb_ms).toBe(11);
      expect(assistant.total_ms).toBe(22);
      expect(h.setSessionTitle).toHaveBeenCalledWith("resumed title");
      expect(h.setSessionUsage).toHaveBeenCalled();
      expect(h.setBgPolling).toHaveBeenCalledWith(null);
    });
    it("resumes after the last SSE cursor and appends only new content", async () => {
      const h = harness();
      const ac = new AbortController();
      async function* dropped() {
        yield { event_id: 1, content: "hel" };
        yield { event_id: 2, content: "lo" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        // Defensive dedupe: even an accidentally replayed old event must not duplicate text.
        { event_id: 1, content: "hel" },
        { event_id: 2, content: "lo" },
        { event_id: 3, content: " world" },
        { event_id: 4, done: true, message_id: 42 },
      ]));
      await consume(dropped(), [user], h.actions, false, ac.signal);
      expect(streamResume).toHaveBeenCalledWith("fixture-session", ac.signal, 2, undefined);
      expect(h.messages().find(m => m.id === 42)?.content).toBe("hello world");
    });
    it("passes the observed run identity so an old cursor cannot attach to a new run", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 3, run_id: "run-old", content: "old" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 4, run_id: "run-old", content: " new" },
        { event_id: 5, run_id: "run-old", done: true, message_id: 42 },
      ]));
      await consume(dropped(), [user], h.actions);
      expect(streamResume).toHaveBeenCalledWith("fixture-session", undefined, 3, "run-old");
      expect(h.messages().find(m => m.id === 42)?.content).toBe("old new");
    });
    it("keeps post-start prose through a marked progress replay and its valid terminal", async () => {
      const h = harness();
      const progress = { run_id: "run-1", tool: "progress_note", id: "model-id", progress_call_id: "report-id" };
      await consume(chunks([
        { event_id: 1, run_id: "run-1", content: "before" },
        { ...progress, event_id: 2, state: "start" },
        { event_id: 3, run_id: "run-1", content: "final" },
        { ...progress, event_id: 4, state: "start" }, // Same call, a new event sequence.
        { ...progress, event_id: 5, state: "done", public_progress: "explicit report" },
        { event_id: 6, run_id: "run-1", content: " answer", done: true, message_id: 42 },
      ]), [user], h.actions);
      const assistant = h.messages().find(m => m.id === 42);
      expect(assistant?.content).toBe("final answer");
      expect(assistant?.toolSteps).toHaveLength(1);
      expect(assistant?.toolSteps?.[0].public_progress).toBe("explicit report");
      expect(assistant?.toolSteps?.[0].thought).toBeUndefined();
    });
    it("does not restore the pre-tool prose if an unmarked progress run has no later text", async () => {
      const h = harness();
      await consume(chunks([
        { event_id: 1, run_id: "run-1", content: "before" },
        { event_id: 2, run_id: "run-1", tool: "progress_note", state: "start" },
        { event_id: 3, run_id: "run-1", done: true, message_id: 42 },
      ]), [user], h.actions);
      const assistant = h.messages().find(m => m.id === 42);
      expect(assistant?.content).toBe("");
      expect(assistant?.toolSteps).toBeUndefined();
    });
    it("does not continue an old run when resume reports a run mismatch", async () => {
      const h = harness();
      async function* dropped() {
        yield { event_id: 3, run_id: "run-old", content: "stale" };
        throw new Error("SSE connection dropped");
      }
      vi.mocked(streamResume).mockRejectedValueOnce(new Error("请求失败（409）。"));
      await consume(dropped(), [user], h.actions);
      expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
      expect(h.messages().find(m => m.id === 42)?.content).toBe("main");
    });
    it("passes cursor zero before the first event so reconnect does not replay it", async () => {
      const h = harness();
      async function* dropped() { throw new Error("SSE connection dropped"); }
      vi.mocked(streamResume).mockResolvedValueOnce(chunks([
        { event_id: 1, content: "first" }, { event_id: 2, done: true, message_id: 42 },
      ]));
      await consume(dropped(), [user], h.actions);
      expect(streamResume).toHaveBeenCalledWith("fixture-session", undefined, 0, undefined);
      expect(h.messages().find(m => m.id === 42)?.content).toBe("first");
    });
    it("surfaces a reconnect HTTP error instead of the original network error", async () => {
      const h = harness();
      async function* dropped() { throw new Error("SSE connection dropped"); }
      vi.mocked(streamResume).mockRejectedValueOnce(new Error("Ethan 服务内部错误（503）"));
      const result = await consume(dropped(), [user], h.actions);
      expect(h.messages().find(m => m.role === "assistant")?.error).toContain("503");
      if (name === "Desktop") expect(result.failed).toBe(true);
    });
    it("promotes its placeholder without changing a later legitimate side message", async () => {
      const h = harness();
      await consume(chunks([{ content: "main" }, { new_message: true, content: "side" },
        { done: true, message_id: 42, usage: { input: 1, output: 1 } }]), [user], h.actions);
      expect(h.messages().map(m => m.content)).toEqual(["hi", "main", "side"]);
      expect(h.messages()[1].id).toBe(42);
      expect(h.messages()[2].id).not.toBe(42);
    });
    for (const timer of [false, true]) {
      it(`fresh-page terminal return blocks even delivered late ${timer ? "timer" : "rAF"}`, async () => {
        const h = harness(true);
        async function* dropped() {
          yield { content: "main" };
          if (timer) { frameCallbacks[0](); yield { content: "" }; yield { content: "more" }; }
          throw new Error("SSE connection dropped");
        }
        await consume(dropped(), [user], h.actions);
        h.drain();
        expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
        expect(timer ? timerCallbacks : frameCallbacks).toHaveLength(1);
        expect(timer ? clearTimeout : cancelAnimationFrame).toHaveBeenCalled();
        for (const cb of [...frameCallbacks, ...timerCallbacks]) cb();
        h.drain();
        expect(h.messages().filter(m => m.role === "assistant")).toHaveLength(1);
        expect(h.messages().find(m => m.id === 42)?.content).toBe("main");
      });
    }
  });
}
