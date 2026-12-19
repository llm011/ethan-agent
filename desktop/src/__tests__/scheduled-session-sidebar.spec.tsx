import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ list: vi.fn(), pinned: vi.fn() }));
vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSessions: mocks.list,
  fetchPinnedSessions: mocks.pinned,
  fetchSchedules: vi.fn(async () => []),
  fetchModes: vi.fn(async () => []),
  fetchPoll: vi.fn(async () => ({ sessions: [] })),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/chat/new", useSearchParams: () => new URLSearchParams() }));
vi.mock("next/image", () => ({ default: () => null }));
vi.mock("../../../web/node_modules/next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/chat/new" }));
vi.mock("../../../web/node_modules/next/image", () => ({ default: () => null }));
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn(), useLocation: () => ({ pathname: "/chat/new", search: "" }) }));
vi.mock("@/components/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("../../../web/app/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "up" }) }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: async () => "test" }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: vi.fn() }));

vi.mock("@/components/chat/message-list", () => ({ MessageList: () => null }));
import { AllSessionsView as DesktopAllSessions } from "../components/all-sessions-view";
const allSessionsPath = new URL("../../../web/components/all-sessions-view.tsx", import.meta.url).pathname;
const { AllSessionsView: WebAllSessions } = await import(/* @vite-ignore */ allSessionsPath);
import { Sidebar as DesktopSidebar } from "../components/Sidebar";
const webPath = new URL("../../../web/components/sidebar.tsx", import.meta.url).pathname;
const { Sidebar: WebSidebar } = await import(/* @vite-ignore */ webPath);

afterEach(() => { cleanup(); vi.clearAllMocks(); localStorage.clear(); });

for (const [name, Sidebar] of [["Desktop", DesktopSidebar], ["Web", WebSidebar]] as const) {
  describe(`${name} 定时会话侧栏隔离`, () => {
    it("无前缀执行会话仅在专属菜单显示，置顶不泄漏；普通创建任务对话保留且重命名不改变分类", async () => {
      const scheduled = { id: "scheduled", title: "晨间报告", source: "schedule", pinned_at: 1, model: "m", created_at: 1, updated_at: 1 };
      const ordinary = { id: "ordinary", title: "创建定时提醒的普通对话", source: "desktop", model: "m", created_at: 1, updated_at: 1 };
      mocks.list.mockImplementation(async (...args: unknown[]) => args[10] === "scheduled" ? [scheduled] : args[7] || args[3] ? [] : [scheduled, ordinary]);
      mocks.pinned.mockResolvedValue([scheduled]);
      render(<Sidebar />);
      await screen.findByText(ordinary.title);
      expect(screen.queryByText(scheduled.title)).toBeNull();
      expect(screen.queryByText("置顶")).toBeNull();
      await waitFor(() => expect(mocks.list.mock.calls.some(args => args[10] === "scheduled" && args[7] === undefined)).toBe(true));
      fireEvent.click(screen.getByText("定时任务(对话)"));
      expect(screen.getAllByText(scheduled.title)).toHaveLength(1);
      fireEvent(window, new CustomEvent("session:title-updated", { detail: { sessionId: scheduled.id, title: "报告已重命名" } }));
      expect(screen.getAllByText("报告已重命名")).toHaveLength(1);
      fireEvent.click(screen.getByText("定时任务(对话)"));
      expect(screen.queryByText("报告已重命名")).toBeNull();
      expect(screen.getByText(ordinary.title)).toBeInTheDocument();
    });
  });
}

for (const [name, AllSessions] of [["Desktop", DesktopAllSessions], ["Web", WebAllSessions]] as const) {
  it(`${name} 全部对话的定时筛选使用 category 并展示无前缀标题`, async () => {
    const scheduled = { id: "scheduled", title: "改名后的报告", source: "schedule", model: "m", created_at: 1, updated_at: 1 };
    const ordinary = { id: "ordinary", title: "创建定时提醒的普通对话", source: "desktop", model: "m", created_at: 1, updated_at: 1 };
    mocks.list.mockImplementation(async (...args: unknown[]) => args[10] === "scheduled" ? [scheduled] : [ordinary, scheduled]);
    render(<AllSessions onSelectSession={vi.fn()} />);
    await screen.findByText(ordinary.title);
    expect(screen.queryByText(scheduled.title)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^定时$/ }));
    await screen.findByText(scheduled.title);
    expect(screen.queryByText(ordinary.title)).toBeNull();
    expect(mocks.list.mock.calls.some(args => args[10] === "scheduled" && args[7] === undefined)).toBe(true);
  });
}
