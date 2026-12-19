import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  list: vi.fn(async (...args: unknown[]) => {
    if (args[10] === "scheduled") return [{ id: "s", title: "定时", source: "schedule", model: "m", created_at: 1, updated_at: 1 }];
    if (args[7] === "[心跳]") return [{ id: "h", title: "[心跳] 检查", source: "heartbeat", model: "m", created_at: 1, updated_at: 1 }];
    if (args[3] === "browser-extension") return [{ id: "e", title: "插件会话", source: "browser-extension", model: "m", created_at: 1, updated_at: 1 }];
    return [{ id: "o", title: "普通会话", source: "web", model: "m", created_at: 1, updated_at: 1 }];
  }),
  search: "?category=scheduled",
}));

vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  fetchSessions: mocks.list,
  fetchModes: vi.fn(async () => []),
  fetchSession: vi.fn(async () => ({ messages: [] })),
  deleteSession: vi.fn(async () => undefined),
  renameSession: vi.fn(async () => undefined),
  pinSession: vi.fn(async () => undefined),
  unpinSession: vi.fn(async () => undefined),
  deleteSessionsBatch: vi.fn(async () => ({ deleted: 0 })),
  toggleDoneSessionsBatch: vi.fn(async () => ({ updated: 0, missing: 0, skipped: 0 })),
  cleanupTrivialSessions: vi.fn(async () => ({ deleted: 0 })),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/sessions", useSearchParams: () => new URLSearchParams(mocks.search) }));
vi.mock("next/image", () => ({ default: () => null }));
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn(), useLocation: () => ({ pathname: "/sessions", search: mocks.search }) }));
vi.mock("@/components/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/app/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "up" }) }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: async () => "test" }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: vi.fn() }));
vi.mock("@/components/chat/message-list", () => ({ MessageList: () => null }));

import { AllSessionsView as DesktopAllSessions } from "../components/all-sessions-view";
const webPath = new URL("../../../web/components/all-sessions-view.tsx", import.meta.url).pathname;
const { AllSessionsView: WebAllSessions } = await import(/* @vite-ignore */ webPath);

afterEach(() => { cleanup(); vi.clearAllMocks(); });

for (const [name, View] of [["Desktop", DesktopAllSessions], ["Web", WebAllSessions]] as const) {
  it(`${name} 从 URL 自动应用分类与渠道筛选`, async () => {
    mocks.search = "?category=scheduled";
    render(<View onSelectSession={vi.fn()} />);
    await waitFor(() => expect(mocks.list.mock.calls.some(args => args[10] === "scheduled" && args[7] === undefined)).toBe(true));
    // source param browser-extension
    cleanup();
    mocks.list.mockClear();
    mocks.search = "?source=browser-extension";
    render(<View onSelectSession={vi.fn()} />);
    await waitFor(() => expect(mocks.list.mock.calls.some(args => args[3] === "browser-extension")).toBe(true));
  });
}
