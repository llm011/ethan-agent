/**
 * 「全部历史对话」归档浏览回归（桌面端 + Web）。
 *
 * 覆盖：
 * 1. 底部「加载已归档会话」按钮：从最新备份开始逐库分页加载，当前库读完再点切下一个备份；
 * 2. 归档卡片显示「已归档」徽标、隐藏置顶/完成/编辑/删除操作，预览走归档只读详情接口，
 *    预览底部不提供「进入对话」（归档会话不在主库）；
 * 3. 搜索时走跨库搜索接口合并主库 + 归档结果，归档结果同样有徽标。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";

const mocks = vi.hoisted(() => ({
  fetchSessions: vi.fn(),
  searchAllSessions: vi.fn(),
  listArchives: vi.fn(),
  fetchArchiveSessions: vi.fn(),
  fetchArchiveSession: vi.fn(),
  fetchSession: vi.fn(),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchSessions: (...a: unknown[]) => mocks.fetchSessions(...(a as [])),
    searchAllSessions: (...a: unknown[]) => mocks.searchAllSessions(...(a as [])),
    listArchives: (...a: unknown[]) => mocks.listArchives(...(a as [])),
    fetchArchiveSessions: (...a: unknown[]) => mocks.fetchArchiveSessions(...(a as [])),
    fetchArchiveSession: (...a: unknown[]) => mocks.fetchArchiveSession(...(a as [])),
    fetchSession: (...a: unknown[]) => mocks.fetchSession(...(a as [])),
    fetchModes: vi.fn(async () => []),
  };
});

vi.mock("@/components/chat/message-list", () => ({
  MessageList: () => <div data-testid="message-list" />,
}));

import { AllSessionsView as DesktopAllSessions } from "@/components/all-sessions-view";
const allSessionsPath = new URL("../../../web/components/all-sessions-view.tsx", import.meta.url).pathname;
const { AllSessionsView: WebAllSessions } = await import(/* @vite-ignore */ allSessionsPath);

const mainSessions = [
  { id: "m1", title: "主库对话", model: "m", created_at: 1, updated_at: 10, source: "web" },
];
const archivedOld = [
  { id: "a1", title: "归档旧对话", model: "m", created_at: 1, updated_at: 5, source: "web", is_archived: true, archive_file: "sessions.2026-01-01~2026-02-01.db" },
];
const archivedNew = [
  { id: "n1", title: "归档新对话", model: "m", created_at: 1, updated_at: 9, source: "web", is_archived: true, archive_file: "sessions.2026-02-01~2026-03-01.db" },
];

for (const [name, AllSessions] of [["Desktop", DesktopAllSessions], ["Web", WebAllSessions]] as const) {
  describe(`${name} 全部历史对话 · 归档浏览`, () => {
    beforeEach(() => {
      vi.clearAllMocks();
      mocks.fetchSessions.mockResolvedValue([...mainSessions]);
      mocks.searchAllSessions.mockResolvedValue({ sessions: [], total: 0, file: "" });
      mocks.listArchives.mockResolvedValue({
        archives: [
          { file: "sessions.2026-01-01~2026-02-01.db", start_date: "2026-01-01", end_date: "2026-02-01", size_bytes: 1, created_at: 1 },
          { file: "sessions.2026-02-01~2026-03-01.db", start_date: "2026-02-01", end_date: "2026-03-01", size_bytes: 1, created_at: 2 },
        ],
      });
      // 最新备份有 1 条；更早的备份有 1 条（每次点击读一个备份的一页）
      mocks.fetchArchiveSessions.mockImplementation(async (file: string, _limit: number, offset: number) => {
        if (file === "sessions.2026-02-01~2026-03-01.db") {
          return { sessions: offset < 1 ? archivedNew : [], total: 1, file };
        }
        return { sessions: offset < 1 ? archivedOld : [], total: 1, file };
      });
      mocks.fetchArchiveSession.mockResolvedValue({
        id: "n1", title: "归档新对话", model: "m", is_archived: true,
        archive_file: "sessions.2026-02-01~2026-03-01.db", messages: [],
      });
      mocks.fetchSession.mockResolvedValue({ id: "m1", title: "主库对话", model: "m", messages: [] });
    });

    afterEach(() => cleanup());

    it("点击按钮先加载最新备份，归档卡片带「已归档」徽标且隐藏主库操作", async () => {
      render(<AllSessions onSelectSession={vi.fn()} />);
      await screen.findByText("主库对话");

      fireEvent.click(screen.getByRole("button", { name: /加载已归档会话/ }));

      await screen.findByText("归档新对话");
      expect(mocks.listArchives).toHaveBeenCalledTimes(1);
      // 最新备份优先（列表升序，取最后一个）
      expect(mocks.fetchArchiveSessions.mock.calls[0][0]).toBe("sessions.2026-02-01~2026-03-01.db");
      expect(mocks.fetchArchiveSessions.mock.calls[0][2]).toBe(0);

      // 归档卡片有徽标；整页的置顶/完成/编辑/删除按钮只属于主库卡片
      const badge = screen.getByText("已归档");
      expect(badge).toBeTruthy();
      // 只有主库卡片（1 张）保留操作按钮，归档卡片不渲染
      expect(screen.getAllByTitle("置顶")).toHaveLength(1);
      expect(screen.getAllByTitle(/^标记完成（仅标识标题|^取消完成标记（仅标识标题/)).toHaveLength(1);
    });

    it("当前备份读完后再次点击加载下一个备份", async () => {
      render(<AllSessions onSelectSession={vi.fn()} />);
      await screen.findByText("主库对话");

      // 第一次：最新备份第 1 页（返回全部 2 条，total=2 → 读完）
      fireEvent.click(screen.getByRole("button", { name: /加载已归档会话/ }));
      await screen.findByText("归档新对话");
      expect(mocks.fetchArchiveSessions.mock.calls[0][0]).toBe("sessions.2026-02-01~2026-03-01.db");

      // 第二次：切到更早的备份
      fireEvent.click(screen.getByRole("button", { name: /加载已归档会话/ }));
      await screen.findByText("归档旧对话");
      const lastCall = mocks.fetchArchiveSessions.mock.calls.at(-1)!;
      expect(lastCall[0]).toBe("sessions.2026-01-01~2026-02-01.db");
      expect(lastCall[2]).toBe(0);
    });

    it("点归档卡片走归档只读详情，预览底部不提供「进入对话」", async () => {
      render(<AllSessions onSelectSession={vi.fn()} />);
      await screen.findByText("主库对话");

      fireEvent.click(screen.getByRole("button", { name: /加载已归档会话/ }));
      await screen.findByText("归档新对话");
      fireEvent.click(screen.getByText("归档新对话"));

      await waitFor(() =>
        expect(mocks.fetchArchiveSession).toHaveBeenCalledWith(
          "sessions.2026-02-01~2026-03-01.db", "n1"
        )
      );
      expect(mocks.fetchSession).not.toHaveBeenCalled();
      expect(await screen.findByText(/已归档会话（只读预览）/)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "进入对话" })).toBeNull();
    });

    it("搜索走跨库搜索接口，归档搜索结果同样显示徽标", async () => {
      mocks.searchAllSessions.mockResolvedValue({
        sessions: [
          { id: "m1", title: "主库对话", model: "m", created_at: 1, updated_at: 10, source: "web" },
          { id: "a1", title: "归档旧对话", model: "m", created_at: 1, updated_at: 5, source: "web", is_archived: true, archive_file: "sessions.2026-01-01~2026-02-01.db" },
        ],
        total: 2,
        file: "",
      });
      render(<AllSessions onSelectSession={vi.fn()} />);
      await screen.findByText("主库对话");

      fireEvent.change(screen.getByPlaceholderText("搜索对话..."), { target: { value: "对话" } });

      await waitFor(() =>
        expect(mocks.searchAllSessions).toHaveBeenCalledWith(
          "对话", 21, 0, undefined, undefined, true, true, undefined, undefined, true, undefined
        )
      );
      // 高亮会用 <span> 包住搜索词，按整段标题文本匹配
      await screen.findByText((_, el) => el?.tagName === "H3" && el.textContent === "归档旧对话");
      expect(screen.getByText("已归档")).toBeTruthy();
    });
  });
}
