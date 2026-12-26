import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

// 会话行的键盘可达性契约：
// - 行本身是 Tab 停靠点（tabIndex=0 + role=group + aria-label），
//   因为行内操作区默认 display:none（仅 hover 显示），没有行停靠点，
//   键盘用户永远到不了「置顶 / 标记完成 / 更多操作」。
// - 行聚焦后按 Enter/Space 打开会话。
// - 焦点在嵌套按钮上时按键归按钮处理，不得冒泡触发行打开
//   （否则一次 Enter 会同时「标记完成 + 打开会话」）。

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  navigate: vi.fn(),
  list: vi.fn(async (...args: unknown[]) => {
    if (args[10] === "scheduled" || args[7] || args[3]) return [];
    return [
      { id: "s1", title: "普通会话一", source: "web", model: "m", created_at: 1, updated_at: 2 },
      { id: "s2", title: "普通会话二", source: "web", model: "m", created_at: 1, updated_at: 3 },
    ];
  }),
  pinned: vi.fn(async () => []),
}));

vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSessions: mocks.list,
  fetchPinnedSessions: mocks.pinned,
  fetchSchedules: vi.fn(async () => []),
  fetchModes: vi.fn(async () => []),
  fetchPoll: vi.fn(async () => ({ sessions: [] })),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mocks.push, replace: vi.fn() }),
  usePathname: () => "/chat/new",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/image", () => ({ default: () => null }));
vi.mock("react-router-dom", () => ({ useNavigate: () => mocks.navigate, useLocation: () => ({ pathname: "/chat/new", search: "" }) }));
vi.mock("@/components/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/app/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "up" }) }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: async () => "test" }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: vi.fn() }));
vi.mock("@/components/chat/message-list", () => ({ MessageList: () => null }));

import { Sidebar as DesktopSidebar } from "../components/Sidebar";
const webPath = new URL("../../../web/components/sidebar.tsx", import.meta.url).pathname;
const { Sidebar: WebSidebar } = await import(/* @vite-ignore */ webPath);

afterEach(() => { cleanup(); vi.clearAllMocks(); localStorage.clear(); });

for (const [name, Sidebar, navMock] of [
  ["Desktop", DesktopSidebar, mocks.navigate],
  ["Web", WebSidebar, mocks.push],
] as const) {
  describe(`${name} 会话行键盘可达性`, () => {
    it("行是可聚焦的 group，带会话名 aria-label", async () => {
      render(<Sidebar />);
      await screen.findByText("普通会话一");
      const row = screen.getByRole("group", { name: /会话：普通会话一/ });
      expect(row).toHaveAttribute("tabindex", "0");
    });

    it("行聚焦后 Enter 打开对应会话", async () => {
      render(<Sidebar />);
      await screen.findByText("普通会话一");
      const row = screen.getByRole("group", { name: /会话：普通会话一/ });
      row.focus();
      fireEvent.keyDown(row, { key: "Enter" });
      await waitFor(() => expect(navMock).toHaveBeenCalledWith("/chat/s1"));
    });

    it("焦点在嵌套按钮上按 Enter 不重复触发行导航", async () => {
      render(<Sidebar />);
      await screen.findByText("普通会话一");
      const row = screen.getByRole("group", { name: /会话：普通会话一/ });
      const more = row.querySelector<HTMLButtonElement>("button[title='更多操作']");
      expect(more).not.toBeNull();
      more!.focus();
      // 模拟按钮自身的 Enter 激活 + 事件冒泡到行：行处理器必须忽略。
      fireEvent.keyDown(more!, { key: "Enter", bubbles: true });
      expect(navMock).not.toHaveBeenCalled();
    });

    it("操作区带 focus-within 显示类，键盘聚焦行内元素时可见", async () => {
      render(<Sidebar />);
      await screen.findByText("普通会话一");
      const row = screen.getByRole("group", { name: /会话：普通会话一/ });
      const wrap = row.querySelector(".group-focus-within\\:visible");
      expect(wrap).not.toBeNull();
      // 置顶按钮（共享 Button 原语，仍是原生 button）在键盘聚焦时也要从 hidden 切到显示
      const pinBtn = row.querySelector("button[title='置顶'], button[title='取消置顶']");
      expect(pinBtn?.className).toContain("group-focus-within:block");
      expect(pinBtn).toHaveAttribute("data-slot", "button");
    });
  });
}
