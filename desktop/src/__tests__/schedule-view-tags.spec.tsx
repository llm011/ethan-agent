import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ list: vi.fn(), update: vi.fn(async () => {}), create: vi.fn(async () => {}) }));
vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSchedules: mocks.list, fetchSessions: vi.fn(async () => []), updateSchedule: mocks.update, createSchedule: mocks.create,
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), useSearchParams: () => new URLSearchParams() }));
vi.mock("../../../web/node_modules/next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), useSearchParams: () => new URLSearchParams() }));
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn(), useSearchParams: () => [new URLSearchParams(), vi.fn()] }));
vi.mock("@/components/header-fillet", () => ({ HeaderFillet: () => null }));
vi.mock("@ethan/shared/components/wysiwyg-markdown-editor", () => ({ WysiwygMarkdownEditor: () => null }));
import { ScheduleView as Desktop } from "../components/schedule-view";
import { ScheduleView as Web } from "../../../web/components/schedule-view";

afterEach(() => { cleanup(); vi.clearAllMocks(); });

for (const [name, Component] of [["Desktop", Desktop], ["Web", Web]] as const) {
  describe(`${name} schedule task labels and pause switch`, () => {
    it("hides paused even in search, shows via switch, OR filters, and saves all edited tags", async () => {
      const date = new Date(); date.setHours(23, 0, 0, 0);
      const base = { trigger: "cron", prompt: "同一内容", session_id: "s", category: "recurring", cron: "0 9 * * *" };
      mocks.list.mockResolvedValue([
        { ...base, id: "a", name: "active-work", scene: "work", tags: ["alpha", "beta"], status: "active", next_run_time: date.toISOString() },
        { ...base, id: "p", name: "paused-work", scene: "work", tags: ["alpha"], status: "paused", next_run_time: null },
        { ...base, id: "l", name: "active-life", scene: "life", tags: ["gamma"], status: "active", next_run_time: date.toISOString() },
      ]);
      render(<Component />);
      await screen.findByText("active-work");
      // 默认「全部标签」：工作与生活都展示，仅隐藏暂停项
      expect(screen.queryByText("paused-work")).toBeNull();
      expect(screen.getByText("active-life")).toBeTruthy();
      fireEvent.change(screen.getByLabelText("搜索定时任务"), { target: { value: "paused-work" } });
      expect(screen.queryByText("paused-work")).toBeNull();
      fireEvent.click(screen.getByRole("checkbox", { name: "显示已暂停" }));
      expect(await screen.findByText("paused-work")).toBeTruthy();
      expect(screen.queryByText("待定")).toBeNull();
      fireEvent.click(screen.getByText("清除"));
      // 先只选「生活」：只剩生活
      fireEvent.click(screen.getByRole("button", { name: /^生活 1$/ }));
      expect(screen.getByText("active-life")).toBeTruthy();
      expect(screen.queryByText("active-work")).toBeNull();
      // 关键：再选「工作」不再把生活顶掉——场景标签也可自由叠加（OR）
      fireEvent.click(screen.getByRole("button", { name: /^工作 / }));
      expect(screen.getByText("active-work")).toBeTruthy();
      expect(screen.getByText("active-life")).toBeTruthy();
      expect(screen.getByRole("button", { name: /^工作 / })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByRole("button", { name: /^生活 / })).toHaveAttribute("aria-pressed", "true");
      // 叠加自定义标签 alpha：仍取并集
      fireEvent.click(screen.getByRole("button", { name: /^alpha / }));
      expect(screen.getByText("active-work")).toBeTruthy();
      expect(screen.getByText("active-life")).toBeTruthy();
      // 回到与原流程一致的「只看工作」：先清空再选工作
      fireEvent.click(screen.getByRole("button", { name: "全部标签" }));
      fireEvent.click(screen.getByRole("button", { name: /^工作 / }));
      fireEvent.click(screen.getByRole("button", { name: "列表" }));
      fireEvent.click(screen.getByText("active-work"));
      await screen.findByText("编辑定时任务");
      fireEvent.click(screen.getByLabelText("移除标签 alpha"));
      fireEvent.click(screen.getByLabelText("添加标签"));
      fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "new" } });
      fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Enter" });
      fireEvent.click(screen.getByText("保存"));
      await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("a", expect.objectContaining({ tags: ["beta", "new"], scene: "work" })));
      expect(screen.getByText("new")).toBeTruthy();
    });
  });
}
