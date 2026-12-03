import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import desktopSendSource from "../src/components/chat/use-chat-send.ts?raw";
import desktopLifecycleSource from "../src/components/chat/use-chat-lifecycle.ts?raw";
const desktopChatViewSource = desktopSendSource + desktopLifecycleSource;
import webSendSource from "../../web/components/chat/use-chat-send.ts?raw";
import webLifecycleSource from "../../web/components/chat/use-chat-lifecycle.ts?raw";
const webChatViewSource = webSendSource + webLifecycleSource;
import type { StreamChunk } from "../src/lib/api-chat";

// Runtime API contract tests use global fetch so both platforms' real
// fetchWithTimeout implementations remain covered; no module mocking is needed.
for (const platform of ["Web", "Desktop"] as const) {
  describe(`${platform} SSE resume contract`, () => {
    let api: typeof import("../src/lib/api-chat");
    let request: ReturnType<typeof vi.fn>;

    beforeEach(async () => {
      vi.resetModules();
      request = vi.fn();
      vi.stubGlobal("fetch", request);
      api = platform === "Web"
        ? await import("../../web/lib/api-chat")
        : await import("../src/lib/api-chat");
    });

    afterEach(() => {
      vi.unstubAllGlobals();
      vi.unstubAllEnvs();
      vi.restoreAllMocks();
    });

    function response(chunks: string[], splitAt = Number.POSITIVE_INFINITY): Response {
      const bytes = new TextEncoder().encode(chunks.join(""));
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(bytes.slice(0, splitAt));
          if (splitAt < bytes.length) controller.enqueue(bytes.slice(splitAt));
          controller.close();
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }

    async function collect(stream: AsyncGenerator<StreamChunk> | null): Promise<StreamChunk[]> {
      const chunks: StreamChunk[] = [];
      if (stream) for await (const chunk of stream) chunks.push(chunk);
      return chunks;
    }

    it("parses split SSE id/data lines, CRLF, comments and empty data", async () => {
      request.mockResolvedValue(response([
        ": keepalive\r\nid: 7\r\ndata: {\"content\":\"hello\",\"event_id\":999}\r\n\r\n",
        "id: 8\ndata:{\"tool\":\"read\",\"id\":\"tool-call-1\"}\n\n",
        "data: {\"content\":\"legacy\"}\n\n",
        "data: {\"content\":\"empty\"}\n\n",
        "id: 10\ndata: {\"done\":true}\n\n",
      ], 9));
      const chunks = await collect(api.streamChat([{ role: "user", content: "hi" }]));
      expect(chunks).toEqual([
        { content: "hello", event_id: 7 },
        { tool: "read", id: "tool-call-1", event_id: 8 },
        { content: "legacy" },
        { content: "empty" },
        { done: true, event_id: 10 },
      ]);
    });

    it("uses JSON event_id only when the SSE id line is absent", async () => {
      request.mockResolvedValue(response([
        "data: {\"content\":\"fallback\",\"event_id\":12}\n\n",
        "data: {\"content\":\"tool id is not a cursor\",\"id\":\"call-1\"}\n\n",
        "data: {\"done\":true}\n\n",
      ]));
      const chunks = await collect(api.streamChat([{ role: "user", content: "hi" }]));
      expect(chunks[0].event_id).toBe(12);
      expect(chunks[1].event_id).toBeUndefined();
    });

    it("sends Last-Event-ID and preserves auth and cancellation signal", async () => {
      request.mockResolvedValue(response(["id: 6\ndata: {\"done\":true}\n\n"]));
      const ac = new AbortController();
      await api.streamResume("session/with space", ac.signal, 5);
      const [url, init] = request.mock.calls[0];
      expect(url).toContain(`/chat/${encodeURIComponent("session/with space")}/stream`);
      expect(new Headers(init.headers).get("Last-Event-ID")).toBe("5");
      expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
      expect(init.signal).toBeInstanceOf(AbortSignal);
    });

    it("sends the resume run identity as a query parameter", async () => {
      request.mockResolvedValue(response(["id: 6\ndata: {\"done\":true}\n\n"]));
      await api.streamResume("s", undefined, 5, "run/with space");
      const [url, init] = request.mock.calls[0];
      const parsed = new URL(url, "http://test.local");
      expect(parsed.searchParams.get("run_id")).toBe("run/with space");
      expect(new Headers(init.headers).get("Last-Event-ID")).toBe("5");
    });

    it("omits Last-Event-ID when no cursor was received", async () => {
      request.mockResolvedValue(response(["id: 1\ndata: {\"done\":true}\n\n"]));
      await api.streamResume("s");
      expect(new Headers(request.mock.calls[0][1].headers).has("Last-Event-ID")).toBe(false);
    });

    it("returns null only for 204", async () => {
      request.mockResolvedValueOnce(new Response(null, { status: 204 }));
      await expect(api.streamResume("s")).resolves.toBeNull();
    });

    it.each([401, 404, 409, 500, 503])("rejects HTTP %i instead of treating it as no active run", async (status) => {
      request.mockResolvedValue(new Response(JSON.stringify({ detail: `failure-${status}` }), {
        status, headers: { "Content-Type": "application/json" },
      }));
      await expect(api.streamResume("s", undefined, 3)).rejects.toThrow(`failure-${status}`);
    });

    it("surfaces network failures instead of returning null", async () => {
      request.mockRejectedValue(new TypeError("fetch failed"));
      await expect(api.streamResume("s")).rejects.toThrow("连接不上 Ethan 服务");
    });

    it("passes resumeFromMessage's optional signal to fetch and preserves AbortError", async () => {
      request.mockResolvedValue(response(["id: 1\ndata: {\"done\":true}\n\n"]));
      const ac = new AbortController();
      await collect(api.resumeFromMessage("s", 42, "model/name", ac.signal));
      expect(request.mock.calls[0][0]).toContain(`/chat/s/resume/42?model=model%2Fname`);
      expect(request.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);

      const aborted = new DOMException("Aborted", "AbortError");
      request.mockRejectedValue(aborted);
      await expect(collect(api.resumeFromMessage("s", 42, undefined, ac.signal))).rejects.toBe(aborted);
    });
  });
}

describe("ChatView resume wiring", () => {
  it("passes ac.signal in both initial handleSend streamChat calls", () => {
    for (const source of [desktopChatViewSource, webChatViewSource]) {
      expect(source).toMatch(/streamChat\(chatMessages,\s*selectedModel,\s*sessionId,\s*\{[^}]*signal:\s*ac\.signal/s);
    }
  });

  it("does not turn streamResume failures into a null no-run result", () => {
    for (const source of [desktopChatViewSource, webChatViewSource]) {
      expect(source).not.toMatch(/streamResume\([^\n]*\.catch\(\(\)\s*=>\s*null\)/);
      expect(source).toContain("恢复生成失败");
    }
  });
});
