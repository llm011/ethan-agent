import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ list: vi.fn(), update: vi.fn(async () => {}), create: vi.fn(async () => {}) }));
vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSchedules: mocks.list, fetchSessions: vi.fn(async () => []), updateSchedule: mocks.update, createSchedule: mocks.create,
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("../../../web/node_modules/next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn() }));
vi.mock("@/components/header-fillet", () => ({ HeaderFillet: () => null }));
vi.mock("@ethan/shared/components/md-editor", () => ({ MdEditor: () => null }));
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
      expect(screen.queryByText("paused-work")).toBeNull();
      expect(screen.queryByText("active-life")).toBeNull();
      fireEvent.change(screen.getByLabelText("搜索定时任务"), { target: { value: "paused-work" } });
      expect(screen.queryByText("paused-work")).toBeNull();
      fireEvent.click(screen.getByLabelText("显示已暂停"));
      expect(await screen.findByText("paused-work")).toBeTruthy();
      expect(screen.queryByText("待定")).toBeNull();
      fireEvent.click(screen.getByText("清除"));
      fireEvent.click(screen.getByRole("button", { name: /^生活 1$/ }));
      expect(screen.getByText("active-life")).toBeTruthy();
      expect(screen.queryByText("active-work")).toBeNull();
      expect(screen.getByRole("button", { name: /^工作 / })).toHaveAttribute("aria-pressed", "false");
      fireEvent.click(screen.getByRole("button", { name: /^alpha / }));
      expect(screen.getByText("active-work")).toBeTruthy();
      expect(screen.getByText("active-life")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: /^工作 / }));
      fireEvent.click(screen.getByRole("button", { name: "列表" }));
      fireEvent.click(screen.getByText("active-work"));
      await screen.findByText("编辑定时任务");
      fireEvent.click(screen.getByLabelText("移除标签 alpha"));
      fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "new" } });
      fireEvent.click(screen.getByText("添加"));
      fireEvent.click(screen.getByText("保存"));
      await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("a", expect.objectContaining({ tags: ["beta", "new"], scene: "work" })));
      expect(screen.getByText("new")).toBeTruthy();
    });
  });
}
