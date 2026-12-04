import { afterEach, describe, expect, it, vi } from "vitest";
import * as desktop from "../lib/api-sessions";
import * as web from "../../../web/lib/api-sessions";

vi.mock("../../../web/lib/session-db", () => ({
  isOffline: () => false,
  makeListKey: (params: unknown) => JSON.stringify(params),
  readSessionList: vi.fn(async () => null),
  writeSessionList: vi.fn(async () => {}),
}));

import { writeSessionList } from "../../../web/lib/session-db";

afterEach(() => vi.unstubAllGlobals());

for (const [name, api] of [["Desktop", desktop], ["Web", web]] as const) {
  describe(`${name} 定时会话分类/API`, () => {
    it("无前缀的 schedule 来源重命名后仍分类；普通创建任务对话不被误判", () => {
      expect(api.isScheduledSession({ source: "schedule", title: "晨间报告" })).toBe(true);
      expect(api.isScheduledSession({ source: "schedule", title: "改过名字" })).toBe(true);
      expect(api.isScheduledSession({ source: "desktop", title: "创建每天提醒我的定时任务" })).toBe(false);
      expect(api.isScheduledSession({ source: "desktop", title: "普通对话", is_scheduled: true })).toBe(true);
      expect(api.isScheduledSession({ title: "[定时]旧会话", is_scheduled: false })).toBe(true);
      expect(api.isScheduledSession({ title: "普通对话", is_scheduled: false })).toBe(false);
    });

    it("仅存在 legacy 前缀时剥离，重命名不截断标题", () => {
      expect(api.scheduledSessionTitle("晨间报告")).toBe("晨间报告");
      expect(api.scheduledSessionTitle("[定时] 晨间报告")).toBe("晨间报告");
      expect(api.scheduledSessionTitle("[定时]晨间报告")).toBe("晨间报告");
    });

    it("追加 category，旧参数顺序和 hide_scheduled 保持兼容", async () => {
      const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify({ sessions: [], total: 0 })));
      vi.stubGlobal("fetch", fetchMock);
      await api.fetchSessions(5, 0, undefined, undefined, undefined, false, false, undefined, undefined, undefined, "scheduled");
      let params = new URL(String(fetchMock.mock.calls[0][0]), "http://localhost").searchParams;
      expect(params.get("category")).toBe("scheduled");
      expect(params.has("title_prefixes")).toBe(false);
      await api.fetchSessions(50, 7, "query", "desktop", "", true, true, undefined, undefined, true);
      params = new URL(String(fetchMock.mock.calls[1][0]), "http://localhost").searchParams;
      expect(params.has("category")).toBe(false);
      expect(params.get("source")).toBe("desktop");
      expect(params.get("offset")).toBe("7");
      expect(params.get("hide_scheduled")).toBe("true");
      expect(params.get("hide_background")).toBe("true");
    });
  });
}

it("Web 定时查询缓存不会复用普通列表缓存 key", async () => {
  vi.mocked(writeSessionList).mockClear();
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ sessions: [] }))));
  await web.fetchSessions(100);
  await web.fetchSessions(100, 0, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, "scheduled");
  expect(vi.mocked(writeSessionList).mock.calls[0][0]).not.toBe(vi.mocked(writeSessionList).mock.calls[1][0]);
});
