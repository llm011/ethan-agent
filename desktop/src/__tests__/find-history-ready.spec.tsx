import { useRef } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useConversationFind, ConversationFindBox } from "@ethan/shared/chat/conversation-find";
import { useChatLifecycle as useDesktopLifecycle } from "@/components/chat/use-chat-lifecycle";
// Load the Web implementation at test runtime, not through Desktop's TS alias graph.
const webLifecyclePath = new URL("../../../web/components/chat/use-chat-lifecycle.ts", import.meta.url).pathname;
const { useChatLifecycle: useWebLifecycle } = await import(/* @vite-ignore */ webLifecyclePath);

const mocks = vi.hoisted(() => ({ page: vi.fn(), full: vi.fn() }));
function api() { return { fetchSessionPage: mocks.page, fetchSession: mocks.full,
  fetchModels: async () => [], fetchModes: async () => [], fetchSchedules: async () => [],
  fetchAgentSettings: async () => ({}), fetchOnboardingStatus: async () => ({ first_time: false }) }; }
vi.mock("@/lib/api", () => api());
vi.mock("../../../web/lib/api", () => api());
vi.mock("@/lib/api-base", () => ({ fetchModels: async () => [], fetchModes: async () => [] }));
vi.mock("@/lib/api-settings", () => ({ fetchAgentSettings: async () => ({}) }));
vi.mock("@/lib/api-misc", () => ({ fetchOnboardingStatus: async () => ({}) }));
vi.mock("@/lib/use-cached-resource", () => ({ useCachedResource: () => ({ data: null }) }));
vi.mock("@/lib/session-cache", () => ({ readSessionCache: () => null, mergeSessionPageIntoCache: vi.fn(), writeSessionCache: vi.fn() }));
vi.mock("../../../web/lib/session-db", () => ({ readSessionDetail: async () => null, mergeSessionPageIntoCache: async () => {} }));
vi.mock("@/components/chat/use-chat-stream", () => ({ consumeStream: vi.fn() }));
vi.mock("../../../web/components/chat/use-chat-stream", () => ({ consumeStream: vi.fn() }));

afterEach(() => { cleanup(); vi.clearAllMocks(); });

for (const [platform, lifecycle] of [["Web", useWebLifecycle], ["Desktop", useDesktopLifecycle]] as const) {
  it(`${platform}: initial-page early return after live send releases find's history wait`, async () => {
    let deliver!: (detail: unknown) => void;
    mocks.page.mockReturnValue(new Promise(resolve => { deliver = resolve; }));
    mocks.full.mockResolvedValue({ messages: [] });
    const ready = { current: false };
    const finished = { current: null as string | null };
    const writeMessages = vi.fn();
    const loadOwner = { current: null as string | null };
    function Harness() {
      const rootRef = useRef<HTMLDivElement>(null);
      const store = { switchTo: vi.fn(), queue: [] };
      const state = useRef(new Proxy({
        initialSessionId: "session-a", activeSession: null, streaming: false, sessionTitle: "",
        setMessages: writeMessages, inputStore: store, inputStoreRef: { current: store },
        streamAbortRef: { current: null }, sessionLoadRef: loadOwner,
        lastLoadedSessionRef: { current: null }, olderReqSessionRef: { current: null },
        streamingRef: { current: false }, messages: [],
      } as Record<string, unknown>, { get: (target, name: string) => target[name] ?? (() => {}) }));
      const find = useConversationFind({ sessionKey: "session-a", enabled: true, rootRef, messages: [],
        loadHistory: async signal => {
          while (!ready.current) {
            await new Promise(resolve => setTimeout(resolve, 10));
            if (signal.aborted) return;
          }
          await mocks.full("session-a");
        } });
      const actions = { historyReadyRef: ready, justFinishedRef: finished,
        historyGenerationRef: { current: 0 }, fullHistorySessionRef: { current: null },
        inputRef: { current: null }, fetchAnnotationsFor: vi.fn(), setPendingInjected: vi.fn(),
        handleSendRef: { current: vi.fn() }, find };
      lifecycle(state.current as never, actions as never);
      return <div ref={rootRef}><ConversationFindBox find={find} /></div>;
    }
    render(<Harness />);
    expect(ready.current).toBe(false);
    expect(loadOwner.current).toBe("session-a");
    writeMessages.mockClear(); // Desktop clears the empty list at initial load.
    // Model the send taking ownership while the first page is still in flight.
    finished.current = "session-a";
    fireEvent.keyDown(window, { key: "f", ctrlKey: true });
    await act(async () => deliver({ messages: [], model: "test" }));
    await waitFor(() => expect(mocks.full).toHaveBeenCalledWith("session-a"));
    expect(ready.current).toBe(true);
    expect(loadOwner.current).toBeNull(); // Recovery polling may refresh after load settles.
    expect(finished.current).toBeNull();
    expect(writeMessages).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("0 / 0"));
  });
}
