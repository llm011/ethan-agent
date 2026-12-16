import { afterEach, describe, expect, it, vi } from "vitest";
import * as desktop from "../lib/api-chat";
import * as web from "../../../web/lib/api-chat";

afterEach(() => vi.unstubAllGlobals());
for (const [name, api] of [["Web", web], ["Desktop", desktop]] as const) {
  describe(`${name} recovery API parity`, () => {
    it("GET reads, POST cancels, and POST confirmation is explicit", async () => {
      const fetchMock = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify({ runs: [], run: { message_id: 42 } })));
      vi.stubGlobal("fetch", fetchMock);
      const ac = new AbortController();
      expect(await api.fetchRecoveryRuns(ac.signal)).toEqual({ runs: [], run: { message_id: 42 } });
      expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/runs\/recovery\?ui=1$/);
      expect(fetchMock.mock.calls[0][1]?.method).toBeUndefined();
      await api.cancelRecoveryRun(42);
      expect(String(fetchMock.mock.calls[1][0])).toMatch(/\/runs\/recovery\/42\/cancel$/);
      expect(fetchMock.mock.calls[1][1]?.method).toBe("POST");
      await api.dismissRecoveryRun(42);
      expect(String(fetchMock.mock.calls[2][0])).toMatch(/\/runs\/recovery\/42\/dismiss$/);
      expect(fetchMock.mock.calls[2][1]?.method).toBe("POST");
      await api.resumeRecoveryRun(42);
      expect(JSON.parse(String(fetchMock.mock.calls[3][1]?.body))).toEqual({ confirmed: false });
      await api.resumeRecoveryRun(42, true);
      expect(String(fetchMock.mock.calls[4][0])).toMatch(/\/runs\/recovery\/42\/resume$/);
      expect(JSON.parse(String(fetchMock.mock.calls[4][1]?.body))).toEqual({ confirmed: true });
    });
    it("throws on failed GET and cancel rather than pretending the queue is empty", async () => {
      vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "unavailable" }), { status: 503 })));
      await expect(api.fetchRecoveryRuns()).rejects.toThrow("unavailable");
      await expect(api.cancelRecoveryRun(42)).rejects.toThrow("unavailable");
      await expect(api.resumeRecoveryRun(42, true)).rejects.toThrow("unavailable");
    });
    it("preserves the original manual resume POST endpoint", async () => {
      const fetchMock = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response('data: {"done":true}\n\n'));
      vi.stubGlobal("fetch", fetchMock);
      for await (const chunk of api.resumeFromMessage("a", 42, "selected-model")) expect(chunk.done).toBe(true);
      expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/chat\/a\/resume\/42\?model=selected-model$/);
      expect(fetchMock.mock.calls[0][1]?.method).toBe("POST");
    });
  });
}
