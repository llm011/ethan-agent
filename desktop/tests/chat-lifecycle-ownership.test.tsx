import { act, cleanup, renderHook } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Message } from "@ethan/shared/chat/types";
import { useChatLifecycle as useDesktopLifecycle } from "../src/components/chat/use-chat-lifecycle";
import { useChatLifecycle as useWebLifecycle } from "../../web/components/chat/use-chat-lifecycle";

const { cache, fetchSessionPage, streamResume } = vi.hoisted(() => ({
  cache: { title: "Cached title", model: "cached-model", messages: [{ role: "assistant", content: "Cached reply" }] },
  fetchSessionPage: vi.fn(),
  streamResume: vi.fn(async () => null),
}));

vi.mock("@/lib/api", () => ({
  fetchSessionPage,
  streamResume,
  fetchSession: async () => cache,
  fetchModels: async () => [],
  fetchModes: async () => [],
  fetchAgentSettings: async () => ({}),
  fetchOnboardingStatus: async () => ({}),
}));
vi.mock("@/lib/api-base", () => ({ fetchModels: vi.fn(), fetchModes: vi.fn() }));
vi.mock("@/lib/api-settings", () => ({ fetchAgentSettings: vi.fn() }));
vi.mock("@/lib/api-misc", () => ({ fetchOnboardingStatus: vi.fn() }));
vi.mock("@/lib/api-sessions", () => ({ isScheduledSession: () => false }));
vi.mock("@/lib/use-cached-resource", () => ({ useCachedResource: () => ({}) }));
vi.mock("@/lib/session-cache", () => ({
  readSessionCache: () => ({ detail: cache }),
  mergeSessionPageIntoCache: vi.fn(),
  writeSessionCache: vi.fn(),
}));
vi.mock("@/lib/session-db", () => ({
  readSessionDetail: async () => cache,
  mergeSessionPageIntoCache: vi.fn(),
}));
vi.mock("@/components/chat/chat-helpers", () => ({
  mapDetailMessages: (detail: { messages: Message[] }) => detail.messages,
  historicUsageOf: () => ({ input: 0, output: 0, cache: 0 }),
}));
vi.mock("@/components/chat/use-chat-stream", () => ({ consumeStream: vi.fn() }));

const ref = <T,>(current: T) => ({ current });
const noop = () => {};
const sessionId = "cached-session";

beforeEach(() => {
  fetchSessionPage.mockReset();
  streamResume.mockClear();
});
afterEach(cleanup);

for (const [platform, useLifecycle] of [["Desktop", useDesktopLifecycle], ["Web", useWebLifecycle]] as const) {
  describe(`${platform} chat lifecycle`, () => {
    it("does not replace a new foreground owner with a late initial history response", async () => {
      let deliverHistory!: (value: unknown) => void;
      fetchSessionPage.mockReturnValueOnce(new Promise(resolve => { deliverHistory = resolve; }));
      const streamAbortRef = ref<AbortController | null>(null);
      const streamingRef = ref(false);
      const historyReadyRef = ref(false);
      const sessionLoadRef = ref<string | null>(null);
      const sharedState = {
        initialSessionId: sessionId, streamAbortRef, sessionLoadRef, streamingRef,
        olderReqSessionRef: ref(null), lastLoadedSessionRef: ref(null),
        sessionActiveChecker: (id: string) => () => id === sessionId,
        inputStore: { switchTo: noop }, inputStoreRef: ref({ queue: [] }), models: [],
        setHasOlder: noop, setLoadingOlder: noop, setStopping: noop, setBgPolling: noop,
        setConsentRequest: noop, setCleanupConfirm: noop, setAskUserRequest: noop, setWaitForUserRequest: noop,
        setLoadingSession: noop, setSessionSource: noop, setSessionIsScheduled: noop, setSessionPinnedAt: noop,
        setKernelSessionId: noop, setKernelKind: noop, setSelectedModel: noop, setMode: noop,
        setSessionUsage: noop, setModels: noop, setModes: noop,
      };
      const actions = {
        justFinishedRef: ref(null), historyReadyRef, historyGenerationRef: ref(0), fullHistorySessionRef: ref(null),
        inputRef: ref(null), find: { open: false }, fetchAnnotationsFor: noop, setPendingInjected: noop,
      };
      const useTestLifecycle = useLifecycle as (state: typeof sharedState & Record<string, unknown>, callbacks: typeof actions) => void;
      const { result } = renderHook(() => {
        const [messages, setMessages] = useState<Message[]>([]);
        const [sessionTitle, setSessionTitle] = useState("");
        const [activeSession, setActiveSession] = useState<string | null>(null);
        const [streaming, setStreaming] = useState(false);
        const _setStreaming = (value: boolean) => {
          streamingRef.current = value;
          setStreaming(value);
        };
        useTestLifecycle({ ...sharedState, messages, setMessages, sessionTitle, setSessionTitle,
          activeSession, setActiveSession, setActiveSessionBoth: setActiveSession, streaming, _setStreaming }, actions);
        return { messages, sessionTitle, activeSession, streaming, setMessages, _setStreaming };
      });
      await act(async () => {}); // Let the Web IndexedDB cache resolve before delivering network history.
      expect(result.current.activeSession).toBe(sessionId);
      expect(result.current.messages).toEqual(cache.messages);
      expect(fetchSessionPage).toHaveBeenCalledTimes(1);

      const foregroundOwner = new AbortController();
      const liveMessages: Message[] = [...result.current.messages, { role: "user", content: "New prompt" }];
      act(() => {
        // Same-session send acquires the controller, shows the prompt, and leaves justFinishedRef unset.
        streamAbortRef.current = foregroundOwner;
        result.current._setStreaming(true);
        result.current.setMessages(liveMessages);
      });
      await act(async () => {
        deliverHistory({ ...cache, title: "Old network title", active_run: true,
          messages: [{ role: "assistant", content: "Old network reply" }] });
      });

      expect(result.current.messages).toBe(liveMessages);
      expect(result.current.sessionTitle).toBe(cache.title);
      expect(result.current.streaming).toBe(true);
      expect(streamAbortRef.current).toBe(foregroundOwner);
      expect(foregroundOwner.signal.aborted).toBe(false);
      expect(streamResume).not.toHaveBeenCalled();
      expect(historyReadyRef.current).toBe(true);
      expect(sessionLoadRef.current).toBeNull();
    });

    it("attaches streamResume after loadingSession settles and drains queue when serverRunning drops", async () => {
      vi.useFakeTimers();
      try {
        fetchSessionPage.mockResolvedValue({ ...cache, active_run: false, messages: cache.messages });
        const streamAbortRef = ref<AbortController | null>(null);
        const streamingRef = ref(false);
        const historyReadyRef = ref(false);
        const sessionLoadRef = ref<string | null>(null);
        const handleSend = vi.fn();
        const handleSendRef = ref(handleSend);
        const queue = [{ id: "q1", text: "queued follow-up" }];
        const inputStore = {
          switchTo: noop,
          getQueueForSession: () => [],
          queue,
          removeFromQueue: (id: string) => {
            const idx = queue.findIndex((m) => m.id === id);
            if (idx >= 0) queue.splice(idx, 1);
          },
        };
        const inputStoreRef = ref(inputStore);
        const sharedState = {
          initialSessionId: sessionId, streamAbortRef, sessionLoadRef, streamingRef,
          olderReqSessionRef: ref(null), lastLoadedSessionRef: ref(null),
          displayedSessionRef: ref(sessionId), activeSessionRef: ref(sessionId),
          sessionActiveChecker: (id: string) => () => id === sessionId,
          inputStore, inputStoreRef, models: [],
          setHasOlder: noop, setLoadingOlder: noop, setStopping: noop, setBgPolling: noop,
          setConsentRequest: noop, setCleanupConfirm: noop, setAskUserRequest: noop, setWaitForUserRequest: noop,
          setSessionSource: noop, setSessionIsScheduled: noop, setSessionPinnedAt: noop,
          setKernelSessionId: noop, setKernelKind: noop, setSelectedModel: noop, setMode: noop,
          setSessionUsage: noop, setModels: noop, setModes: noop, setPendingFiles: noop,
        };
        const actions = {
          justFinishedRef: ref(null), historyReadyRef, historyGenerationRef: ref(0), fullHistorySessionRef: ref(null),
          inputRef: ref(null), find: { open: false }, fetchAnnotationsFor: noop, setPendingInjected: noop,
          handleSendRef, handleRefreshSession: noop,
        };
        const useTestLifecycle = useLifecycle as (state: typeof sharedState & Record<string, unknown>, callbacks: typeof actions) => void;

        const { result } = renderHook(() => {
          const [messages, setMessages] = useState<Message[]>([]);
          const [sessionTitle, setSessionTitle] = useState("");
          const [activeSession, setActiveSession] = useState<string | null>(sessionId);
          const [streaming, setStreaming] = useState(false);
          const [loadingSession, setLoadingSession] = useState(false);
          const [stopping] = useState(false);
          const [serverActiveSessions, setServerActiveSessions] = useState<Set<string>>(() => new Set());
          const _setStreaming = (value: boolean) => {
            streamingRef.current = value;
            setStreaming(value);
          };
          useTestLifecycle({
            ...sharedState, messages, setMessages, sessionTitle, setSessionTitle,
            activeSession, setActiveSession, setActiveSessionBoth: setActiveSession,
            streaming, _setStreaming, loadingSession, setLoadingSession, stopping,
            serverActiveSessions,
          }, actions);
          return { loadingSession, setLoadingSession, serverActiveSessions, setServerActiveSessions, streaming };
        });

        await act(async () => {});
        expect(fetchSessionPage).toHaveBeenCalledTimes(1);

        // Simulate loadingSession=true when poll first reports sid as active:
        // bgAttach must NOT fire or mark prevServerRunningRef as handled yet.
        await act(async () => {
          result.current.setLoadingSession(true);
          result.current.setServerActiveSessions(new Set([sessionId]));
        });
        expect(fetchSessionPage).toHaveBeenCalledTimes(1);

        // Once loadingSession settles to false, bgAttach fires.
        await act(async () => {
          result.current.setLoadingSession(false);
        });
        expect(fetchSessionPage).toHaveBeenCalledTimes(2);

        // Now serverActiveSessions clears (run finished) while streaming is false -> queue must drain!
        await act(async () => {
          result.current.setServerActiveSessions(new Set());
        });
        await act(async () => {
          vi.advanceTimersByTime(150);
        });
        expect(handleSend).toHaveBeenCalledTimes(1);
        expect(handleSend).toHaveBeenCalledWith("queued follow-up");
      } finally {
        vi.useRealTimers();
      }
    });
  });
}
