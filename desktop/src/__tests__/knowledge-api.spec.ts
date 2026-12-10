/// <reference types="node" />
import { beforeEach, describe, expect, it, vi } from "vitest";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../lib/api-base", () => ({ fetchWithTimeout: request, getApiUrl: () => "http://desktop", headers: () => ({}) }));
vi.mock("../../../web/lib/api-base", () => ({ fetchWithTimeout: request, API_URL: "http://web", headers: () => ({}) }));
import * as Desktop from "../lib/api-misc";
import * as Web from "../../../web/lib/api-misc";

for (const [name, api] of [["Desktop", Desktop], ["Web", Web]] as const) {
  describe(`${name} knowledge API`, () => {
    beforeEach(() => request.mockReset());
    it("uses results, hybrid by default and limits searches to 1–10", async () => {
      const results = [{ source: "/原始/a.md", title: "A", content: "证据", ref: "opaque#ref", tags: [], score: null }];
      request.mockResolvedValue({ ok: true, json: async () => ({ results }) });
      expect(await api.searchKnowledge("中文 & + # %", 20)).toEqual(results);
      let url = new URL(request.mock.calls[0][0]);
      expect(url.pathname).toBe("/knowledge/search");
      expect(url.searchParams.get("q")).toBe("中文 & + # %");
      expect(url.searchParams.get("mode")).toBe("hybrid");
      expect(url.searchParams.get("limit")).toBe("10");
      expect(url.searchParams.has("semantic")).toBe(false);
      await api.searchKnowledge("q", -1, "keyword");
      url = new URL(request.mock.calls[1][0]);
      expect(url.searchParams.get("mode")).toBe("keyword");
      expect(url.searchParams.get("limit")).toBe("1");
    });
    it.each(["ready", "refreshing", "building", "failed"] as const)("preserves %s status without changing array consumers", async state => {
      const results = [{ source: "a.md", title: "A" }];
      const index_status = { state, may_be_stale: state !== "ready", error: state === "failed" ? "同步错误" : "" };
      request.mockResolvedValue({ ok: true, json: async () => ({ results, index_status }) });
      expect(await api.searchKnowledgeWithStatus("q")).toEqual({ results, index_status });
      expect(await api.searchKnowledge("q")).toEqual(results);
    });
    it("supports servers without local index status", async () => {
      request.mockResolvedValue({ ok: true, json: async () => ({ results: [] }) });
      expect(await api.searchKnowledgeWithStatus("q")).toEqual({ results: [] });
      expect(await api.searchKnowledge("q")).toEqual([]);
    });
    it.each(["/目录/a & b+#%20.md", "https://remote/a?q=中文&x=1#part", "opaque:/ref+#%abc"])("reads full body with source encoded once: %s", async source => {
      const item = { source, title: "A", content: "完整正文", tags: [] };
      request.mockResolvedValue({ ok: true, json: async () => ({ item }) });
      expect(await api.readKnowledge(source)).toEqual(item);
      const url = new URL(request.mock.calls[0][0]);
      expect(url.pathname).toBe("/knowledge/read");
      expect(url.searchParams.get("source")).toBe(source);
      expect(url.searchParams.get("full")).toBe("true");
    });
    it("keeps the no-query list endpoint and CRUD source encoding", async () => {
      request.mockResolvedValue({ ok: true, json: async () => ({ items: [] }) });
      expect(await api.fetchKnowledge()).toEqual([]);
      expect(new URL(request.mock.calls[0][0]).pathname).toBe("/knowledge");
      const source = "/目录/a+#%.md";
      await api.updateKnowledge(source, { title: "A", content: "body", tags: [] });
      expect(request.mock.calls[1][0]).toContain(`/knowledge/${encodeURIComponent(source)}`);
      await api.deleteKnowledge(source);
      expect(request.mock.calls[2][0]).toContain(`/knowledge/${encodeURIComponent(source)}`);
    });
    it.each([400, 404, 409])("surfaces FastAPI detail for %s", async status => {
      request.mockResolvedValue({ ok: false, status, json: async () => ({ detail: `error ${status}` }) });
      await expect(api.readKnowledge("source")).rejects.toThrow(`error ${status}`);
      await expect(api.searchKnowledge("q")).rejects.toThrow(`error ${status}`);
    });
  });
}
