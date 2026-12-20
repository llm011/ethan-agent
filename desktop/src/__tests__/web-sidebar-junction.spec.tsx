import { afterEach, describe, expect, it, vi } from "vitest";
import type { ComponentType } from "react";
import { act, render } from "@testing-library/react";

// 回归：Web 端侧边栏与主区之间不再有贯穿整列的 border-r 竖线。
// 与 layout-junction.spec.tsx 的桌面端断言配对，防止单端改回。

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat",
}));
vi.mock("next/image", () => ({
  default: (props: { alt?: string }) => <img alt={props.alt} />,
}));
vi.mock("../../../web/app/layout-shell", () => ({
  useSidebar: () => ({ sidebarOpen: true, setSidebarOpen: () => {} }),
}));

const sidebarPath = new URL("../../../web/components/sidebar.tsx", import.meta.url).pathname;
const { Sidebar } = (await import(/* @vite-ignore */ sidebarPath)) as {
  Sidebar: ComponentType;
};

describe("Web 侧边栏 / 对话区转角", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("Web 端侧边栏不再带 border-r，中间没有贯穿竖线", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: any) => {
        const url = String(input);
        const body = url.includes("/schedule")
          ? '{"jobs":[]}'
          : url.includes("/modes")
            ? '{"modes":[]}'
            : url.includes("/sessions/pinned")
              ? '{"sessions":[]}'
              : url.includes("/sessions")
                ? "[]"
                : "{}";
        return new Response(body, { status: 200, headers: { "Content-Type": "application/json" } });
      })
    );
    const { container } = render(<Sidebar />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    const aside = container.querySelector("aside");
    expect(aside).toBeTruthy();
    expect(aside!.className).not.toContain("border-r");
  });
});
