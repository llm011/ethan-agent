import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  navigate: vi.fn(),
  pathname: "/chat/new",
  list: vi.fn(async (...args: unknown[]) => {
    if (args[6] === "scheduled") return [{ id: "s", title: "定时", source: "schedule", model: "m", created_at: 1, updated_at: 1 }];
    if (args[7] === "[心跳]") return [{ id: "h", title: "[心跳] 检查", source: "heartbeat", model: "m", created_at: 1, updated_at: 1 }];
    if (args[3] === "browser-extension") return [{ id: "e", title: "插件会话", source: "browser-extension", model: "m", created_at: 1, updated_at: 1 }];
    return [];
  }),
  pinned: vi.fn(async (): Promise<Array<Record<string, unknown>>> => []),
}));

vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSessions: mocks.list,
  fetchPinnedSessions: mocks.pinned,
  fetchSchedules: vi.fn(async () => []),
  fetchModes: vi.fn(async () => []),
  fetchPoll: vi.fn(async () => ({ sessions: [] })),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }), usePathname: () => mocks.pathname, useSearchParams: () => new URLSearchParams() }));
vi.mock("next/image", () => ({ default: () => null }));
vi.mock("react-router-dom", () => ({ useNavigate: () => mocks.navigate, useLocation: () => ({ pathname: mocks.pathname, search: "" }) }));
vi.mock("@/components/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/app/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "up" }) }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: async () => "test" }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: vi.fn() }));
vi.mock("@/components/chat/message-list", () => ({ MessageList: () => null }));

import { Sidebar as DesktopSidebar } from "../components/Sidebar";
const webPath = new URL("../../../web/components/Sidebar.tsx", import.meta.url).pathname;
const { Sidebar: WebSidebar } = await import(/* @vite-ignore */ webPath);

afterEach(() => { cleanup(); vi.clearAllMocks(); localStorage.clear(); });

for (const [name, Sidebar, navMock, prefix] of [
  ["Desktop", DesktopSidebar, mocks.navigate, ""],
  ["Web", WebSidebar, mocks.push, ""],
] as const) {
  describe(`${name} 分类进入全部对话`, () => {
    it("浏览器插件/定时/心跳分类均可进入全部对话并带筛选参数", async () => {
      render(<Sidebar />);
      await screen.findByText("浏览器插件");
      // 展开各分类以渲染其会话，按钮位于分类标题行
      fireEvent.click(screen.getByText("浏览器插件"));
      fireEvent.click(screen.getByText("定时任务(对话)"));
      fireEvent.click(screen.getByText("心跳(对话)"));
      const buttons = await screen.findAllByRole("button", { name: "全部" });
      expect(buttons.length).toBeGreaterThanOrEqual(3);
      for (const btn of buttons) fireEvent.click(btn);
      const calls = (navMock as ReturnType<typeof vi.fn>).mock.calls.map(c => c[0] as string);
      expect(calls.some(url => url === "/sessions?source=browser-extension")).toBe(true);
      expect(calls.some(url => url === "/sessions?category=scheduled")).toBe(true);
      expect(calls.some(url => url === "/sessions?category=heartbeat")).toBe(true);
    });
    it("置顶区可折叠并记住状态", async () => {
      mocks.pinned.mockResolvedValue([{ id: "p1", title: "置顶会话", source: "desktop", model: "m", created_at: 1, updated_at: 1, pinned_at: 1 }]);
      render(<Sidebar />);
      await screen.findByText("置顶会话");
      fireEvent.click(screen.getByText("置顶"));
      expect(screen.queryByText("置顶会话")).toBeNull();
      expect(localStorage.getItem("ethan_sidebar_pinned_expanded")).toBe("0");
      fireEvent.click(screen.getByText("置顶"));
      expect(screen.getByText("置顶会话")).toBeInTheDocument();
      expect(localStorage.getItem("ethan_sidebar_pinned_expanded")).toBe("1");
    });
  });
}
