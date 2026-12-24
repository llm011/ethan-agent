import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  update: vi.fn(async () => {}),
  updatePrompt: vi.fn(async () => {}),
  patch: vi.fn(async () => {}),
  trigger: vi.fn(async () => {}),
  create: vi.fn(async () => {}),
  push: vi.fn(),
  navigate: vi.fn(),
}));

vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSchedules: mocks.list,
  fetchSessions: vi.fn(async () => []),
  updateSchedule: mocks.update,
  updateSchedulePrompt: mocks.updatePrompt,
  patchSchedule: mocks.patch,
  triggerSchedule: mocks.trigger,
  createSchedule: mocks.create,
  renameSession: vi.fn(async () => {}),
  regenSessionTitle: vi.fn(async () => "新标题"),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mocks.push }),
  useSearchParams: () => webSearchParams,
  usePathname: () => "/chat/s1",
}));
vi.mock("../../../web/node_modules/next/navigation", () => ({
  useRouter: () => ({ push: mocks.push }),
  useSearchParams: () => webSearchParams,
  usePathname: () => "/chat/s1",
}));
vi.mock("react-router-dom", () => ({
  useNavigate: () => mocks.navigate,
  useSearchParams: () => [desktopSearchParams, vi.fn()],
  useLocation: () => ({ pathname: "/chat/s1" }),
}));
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ startDragging: vi.fn(), toggleMaximize: vi.fn() }),
}));
vi.mock("@/components/header-fillet", () => ({ HeaderFillet: () => null }));
vi.mock("@/components/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn(), sidebarOpen: false }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "ok" }) }));
vi.mock("@ethan/shared/components/theme-picker", () => ({ ThemePicker: () => null }));
vi.mock("@ethan/shared/components/wysiwyg-markdown-editor", () => ({
  WysiwygMarkdownEditor: ({ value = "", onChange, placeholder }: { value?: string; onChange: (v: string) => void; placeholder?: string }) => (
    <textarea aria-label="任务内容" placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} />
  ),
}));

let webSearchParams = new URLSearchParams();
let desktopSearchParams = new URLSearchParams();

import { ChatHeader as DesktopHeader } from "../components/chat/chat-header";
const webHeaderPath = new URL("../../../web/components/chat/chat-header.tsx", import.meta.url).pathname;
const { ChatHeader: WebHeader } = await import(/* @vite-ignore */ webHeaderPath);
import { ScheduleView as DesktopScheduleView } from "../components/schedule-view";
const webSchedulePath = new URL("../../../web/components/schedule-view.tsx", import.meta.url).pathname;
const { ScheduleView: WebScheduleView } = await import(/* @vite-ignore */ webSchedulePath);

const scrollIntoView = vi.fn();
Element.prototype.scrollIntoView = scrollIntoView;

const future = new Date(Date.now() + 30 * 86400000).toISOString();
const job = {
  id: "j1",
  name: "每日简报",
  next_run_time: future,
  trigger: "cron[hour='9', minute='0']",
  status: "active" as const,
  prompt: "原内容",
  session_id: "s1",
  cron: "0 9 * * *",
  scene: "work",
  tags: ["alpha"],
  category: "recurring",
  cost: {
    window_days: 7, run_count: 3, input_tokens: 1200, cache_tokens: 300,
    cache_hit_rate: 25, average_steps: 2, usage_run_count: 3,
    attribution: "message", unattributed_runs: 0,
  },
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  localStorage.clear();
  webSearchParams = new URLSearchParams();
  desktopSearchParams = new URLSearchParams();
  scrollIntoView.mockClear();
});

for (const [name, ChatHeader, push] of [
  ["Desktop", DesktopHeader, mocks.navigate],
  ["Web", WebHeader, mocks.push],
] as const) {
  describe(`${name} 定时会话顶部定位与详情弹窗`, () => {
    it("顶部 banner 匹配到任务并可查看全部信息、编辑字段与操作", async () => {
      mocks.list.mockResolvedValue([job]);
      render(
        <ChatHeader
          sessionId="s1"
          title="[定时] 每日简报"
          source="schedule"
          isScheduled
          usage={{ input: 0, output: 0, cache: 0 }}
          schedules={[job]}
          onTitleChange={vi.fn()}
        />,
      );
      const banner = await screen.findByRole("button", { name: /查看定时任务详情：每日简报/ });
      expect(screen.getByText("每天 09:00")).toBeTruthy();
      expect(screen.getByText(/下次执行/)).toBeTruthy();

      fireEvent.click(banner);
      await screen.findByText("编辑定时任务");
      expect((screen.getByLabelText("名称") as HTMLInputElement).value).toBe("每日简报");
      expect((screen.getByLabelText("定时规则") as HTMLInputElement).value).toBe("0 9 * * *");
      expect((screen.getByLabelText("任务内容") as HTMLTextAreaElement).value).toBe("原内容");
      expect(screen.getByText("alpha")).toBeTruthy();
      expect(screen.getAllByText("运行中").length).toBeGreaterThanOrEqual(1);

      fireEvent.change(screen.getByLabelText("名称"), { target: { value: "新名字" } });
      fireEvent.change(screen.getByLabelText("定时规则"), { target: { value: "0 10 * * *" } });
      fireEvent.click(screen.getByText("保存"));
      await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("j1", expect.objectContaining({
        title: "新名字", tags: ["alpha"], scene: "work", cron: "0 10 * * *",
      })));
      await waitFor(() => expect(mocks.list).toHaveBeenCalled());

      // 再次打开，修改 prompt
      fireEvent.click(screen.getByRole("button", { name: /查看定时任务详情：每日简报/ }));
      await screen.findByText("编辑定时任务");
      fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "新内容" } });
      fireEvent.click(screen.getByText("保存内容"));
      await waitFor(() => expect(mocks.updatePrompt).toHaveBeenCalledWith("j1", "新内容"));

      // 暂停与立即触发
      fireEvent.click(screen.getByText("暂停"));
      await waitFor(() => expect(mocks.patch).toHaveBeenCalledWith("j1", "paused"));
      fireEvent.click(screen.getByText("立即触发"));
      await waitFor(() => expect(mocks.trigger).toHaveBeenCalledWith("j1"));

      // 在列表中查看
      fireEvent.click(screen.getByText("在任务列表中定位"));
      expect(push).toHaveBeenCalledWith("/schedule?job=j1");
    });

    it("找不到对应任务时仍可从顶部跳到定时任务列表", async () => {
      mocks.list.mockResolvedValue([]);
      render(
        <ChatHeader
          sessionId="s-other"
          title="[定时] 已被删除的任务"
          source="schedule"
          isScheduled
          usage={{ input: 0, output: 0, cache: 0 }}
          schedules={[]}
          onTitleChange={vi.fn()}
        />,
      );
      const link = await screen.findByText("查看定时任务列表");
      fireEvent.click(link);
      expect(push).toHaveBeenCalledWith("/schedule");
    });
  });
}

for (const [name, ScheduleView] of [["Desktop", DesktopScheduleView], ["Web", WebScheduleView]] as const) {
  describe(`${name} 定时任务列表按 job 定位`, () => {
    it("?job= 会展示全部任务、高亮并滚动到目标任务", async () => {
      webSearchParams = new URLSearchParams("job=a");
      desktopSearchParams = new URLSearchParams("job=a");
      const base = { trigger: "cron", prompt: "p", category: "recurring", cron: "0 9 * * *", session_id: "x" };
      mocks.list.mockResolvedValue([
        { ...base, id: "a", name: "active-work", scene: "work", tags: ["alpha"], status: "active", next_run_time: future },
        { ...base, id: "p", name: "paused-work", scene: "work", tags: [], status: "paused", next_run_time: null },
        { ...base, id: "l", name: "active-life", scene: "life", tags: [], status: "active", next_run_time: future },
      ]);
      render(<ScheduleView />);
      await screen.findByText("active-work");
      expect(screen.getByText("paused-work")).toBeTruthy();
      expect(screen.getByText("active-life")).toBeTruthy();
      const target = document.getElementById("schedule-job-a");
      expect(target).toBeTruthy();
      expect(target?.getAttribute("data-highlighted")).toBe("true");
      await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
      expect(scrollIntoView.mock.contexts[0]).toBe(target);
    });
  });
}
