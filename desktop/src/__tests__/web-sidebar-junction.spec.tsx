import { afterEach, describe, expect, it, vi } from "vitest";
import type { ComponentType } from "react";
import { act, render } from "@testing-library/react";

// 契约：Web 端侧边栏与主区之间保留 1px border-r 主题竖线。
// 历史上曾按 #619 去掉贯穿竖线、只留 HeaderFillet 圆弧，但用户反馈圆弧过来后
// 直线断掉很丑（2026-12-24），故加回 border-r：它与圆弧盘 border-l 同 x 对接，
// header 区段由 HeaderFillet 融合块盖住。与 layout-junction.spec.tsx 配对。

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

  it("Web 端侧边栏带 border-r，竖线在圆弧以下接续", async () => {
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
    expect(aside!.className).toContain("border-r");
    expect(aside!.className).toContain("border-border");
  });
});
