import { afterEach, describe, expect, it, vi } from "vitest";
import { act, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Sidebar } from "@/components/Sidebar";
import { SidebarContext } from "@/components/layout-shell";

// 回归：侧栏「+ 新建」按钮的垂直位置。
//
// 2026-12-24 用户截图反馈：「新建」按钮比右侧当前会话标题低一截，而且底边紧贴
// 下方搜索框、没有留白。
//
// 成因：标题行是 `pt-[28px] h-16 items-center`（pt-[28px] 是 macOS 透明标题栏的
// 拖拽区，不能动）。items-center 只在 28~64 这 36px 的内容区里居中，于是按钮中线
// 落在 y=46；而右侧对话区标题是在整条 64px 顶轨里居中的，中线在 y=32——两者差
// 14.5px。按钮高 36px，底边因此正好压到 y=64，也就是搜索框的上沿。
//
// 修法：按钮加 `-mt-[28px]` 抵消顶部 padding，让它按整行 64px 居中（中线 y=32、
// 底边 y=50），与右侧标题同一视觉中线，并和搜索框留出 14px 间距。
//
// jsdom 不做布局计算，这里守住的是「产生上述几何的 class 契约」：
//   1) 按钮的负 margin 必须正好抵消标题行的顶部 padding；
//   2) 标题行仍是 h-16 + items-center，且 pt-[28px] 拖拽区未被改动；
//   3) 按钮留在文档流内（未绝对定位），窄侧栏下才会继续给左侧标题占位；
//   4) 搜索行顶部不留 padding（搜索框上沿仍贴着 y=64，与对话区顶轨底边对齐）。
// 真实像素级验证见本次改动的 Playwright 几何测量（before/after 对比）。

// 从 className 里取出某个任意值工具类的像素数，如 `pt-[28px]` → 28、`-mt-[28px]` → 28。
// 工具类可能出现在串首（前面没有空白），所以用 (?<![\w-]) 而不是「必须有空格」来定界。
function px(className: string, utility: string): number | null {
  const escaped = utility.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = className.match(new RegExp(`(?<![\\w-])-?${escaped}-\\[(-?\\d+)px\\]`));
  return m ? Math.abs(Number(m[1])) : null;
}

function renderSidebar() {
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
  const { container } = render(
    <MemoryRouter>
      <SidebarContext.Provider value={{ sidebarOpen: true, setSidebarOpen: () => {} }}>
        <Sidebar />
      </SidebarContext.Provider>
    </MemoryRouter>
  );
  const aside = container.querySelector("aside")!;
  const headerRow = aside.querySelector("[data-tauri-drag-region]") as HTMLElement;
  const newBtn = aside.querySelector('button[aria-label="新建"]') as HTMLElement;
  const search = aside.querySelector('input[placeholder="搜索历史..."]') as HTMLInputElement;
  const searchRow = search.closest("div.flex.items-center") as HTMLElement;
  return { headerRow, newBtn, searchRow };
}

describe("侧栏「新建」按钮垂直对齐", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("按钮的负 margin 正好抵消标题行顶部 padding，按整行居中", () => {
    const { headerRow, newBtn } = renderSidebar();
    const padTop = px(headerRow.className, "pt");
    const marginTop = px(newBtn.className, "mt");
    expect(padTop, "标题行应保留 pt-[Npx] 拖拽区").not.toBeNull();
    expect(marginTop, "按钮应带 -mt-[Npx]").not.toBeNull();
    // 必须是负 margin：正的会把按钮进一步往下推
    expect(newBtn.className).toMatch(/(?<![\w-])-mt-\[\d+px\]/);
    expect(marginTop, "负 margin 需与顶部 padding 等量，才能回到整行中线").toBe(padTop);
  });

  it("标题行仍是 h-16 + items-center，拖拽区未被改动", () => {
    const { headerRow } = renderSidebar();
    expect(headerRow.className).toContain("h-16");
    expect(headerRow.className).toContain("items-center");
    expect(headerRow.className).toContain("pt-[28px]");
    expect(headerRow.hasAttribute("data-tauri-drag-region")).toBe(true);
  });

  it("按钮留在文档流内，窄侧栏下继续给左侧标题占位", () => {
    const { newBtn } = renderSidebar();
    // 绝对定位会让按钮脱离文档流、不再把左侧标题挤开，窄侧栏下就会盖到标题上
    expect(newBtn.className).not.toMatch(/(?:^|\s)absolute(?:\s|$)/);
    expect(newBtn.className).toContain("shrink-0");
    // 按钮仍是标题行的直接子元素（与 h1 同级，参与同一行的 flex 布局）
    const h1 = newBtn.parentElement!.querySelector("h1");
    expect(h1).toBeTruthy();
    expect(h1!.className).toContain("flex-1");
    expect(h1!.className).toContain("min-w-0");
  });

  it("搜索行顶部不留 padding，搜索框上沿仍贴着标题行底边", () => {
    const { searchRow } = renderSidebar();
    expect(searchRow.className).toContain("pt-0");
    expect(searchRow.className).not.toMatch(/(?:^|\s)pt-\[/);
  });

  it("按钮保持可点击与键盘可达", async () => {
    const { newBtn } = renderSidebar();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(newBtn.tagName).toBe("BUTTON");
    expect(newBtn.getAttribute("aria-label")).toBe("新建");
    expect(newBtn.getAttribute("title")).toBe("新建");
    // 原生 button 天然可聚焦、可由 Enter/Space 触发；未被 disabled 或 tabindex=-1 破坏
    expect(newBtn).not.toBeDisabled();
    expect(newBtn.getAttribute("tabindex")).not.toBe("-1");
  });
});
