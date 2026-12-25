import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Sidebar } from "@/components/Sidebar";
import { SidebarContext } from "@/components/layout-shell";
import { PreviewPanel } from "@/components/preview-panel/preview-panel";
import { PreviewProvider, usePreview, type PreviewFile } from "@/components/preview-panel/preview-context";
import { SCROLLBAR_HIDE_DELAY_MS, SCROLLBAR_VISIBLE_ATTR } from "@/lib/scrollbar-autohide";

// 两个真实滚动容器都接上了自动隐藏：
//   - 左侧：Sidebar 的会话 / 导航列表（标题行、搜索行、底部切换器都在它之外）
//   - 右侧：PreviewPanel 的正文区（顶栏在它之外）
//
// 这里渲染真实组件、用合成数据（stub fetch，不接任何真实服务），断言
// 「带 data-scrollbar-autohide 的元素恰好是那一个滚动容器」，并且滚动时显隐属性
// 真的会翻转。以后有人改了容器结构、或把标记挪到了别的元素上，测试会立刻发现。

const AUTOHIDE = "[data-scrollbar-autohide]";

/** 合成的 markdown 文档：足够长，真实浏览器里会溢出正文区。 */
const SYNTHETIC_MD = Array.from({ length: 60 }, (_, i) => `## 第 ${i + 1} 节\n\n合成文档第 ${i + 1} 节的正文。`).join("\n\n");

function stubFetch(mdBody = SYNTHETIC_MD) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: any) => {
      const url = String(input);
      // 预览正文：/files/download 返回文件内容本身（纯文本）
      if (url.includes("/files/download")) {
        return new Response(mdBody, { status: 200, headers: { "Content-Type": "text/markdown" } });
      }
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
    }),
  );
}

async function renderSidebar() {
  const view = render(
    <MemoryRouter>
      <SidebarContext.Provider value={{ sidebarOpen: true, setSidebarOpen: () => {} }}>
        <Sidebar />
      </SidebarContext.Provider>
    </MemoryRouter>,
  );
  // 侧栏挂载后会拉一轮数据，等状态落定
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  return view;
}

/** 挂载后打开一个合成文件的预览。 */
function OpenOnMount({ file }: { file: PreviewFile }) {
  const { open } = usePreview();
  useEffect(() => { open(file); }, [open, file]);
  return null;
}

function renderPreview(kind: "md" | "html") {
  const file: PreviewFile = { path: "/synthetic/doc", filename: "合成文档", kind };
  return render(
    <PreviewProvider>
      <OpenOnMount file={file} />
      <PreviewPanel />
    </PreviewProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/**
 * 切到假定时器（在触发滚动**之前**调用），之后再用 advanceHideDelay 推进时间。
 *
 * 两个时机约束：
 *   - 必须等 findByText / waitFor 这类异步等待返回之后再切：它们靠真实定时器轮询，
 *     提前切会让它们永远等不到（整组用例超时）；
 *   - 必须在 fireEvent.scroll 之前切：滚动时排下的隐藏定时器用的是当时的 setTimeout，
 *     滚动后才切的话，那个真实定时器不会被假时钟接管，推进时间也触发不了它。
 */
function useFakeTimersNow() {
  vi.useFakeTimers();
}

function advanceHideDelay(ms: number) {
  act(() => { vi.advanceTimersByTime(ms); });
}

describe("左侧 Sidebar 列表的滚动条", () => {
  it("会话 / 导航列表是唯一的自动隐藏滚动容器", async () => {
    stubFetch();
    const { container } = await renderSidebar();
    const marked = container.querySelectorAll(AUTOHIDE);
    expect(marked).toHaveLength(1);
    const list = marked[0] as HTMLElement;
    // 它就是那个 flex-1 overflow-y-auto 的列表容器
    expect(list.className).toContain("overflow-y-auto");
    expect(list.className).toContain("flex-1");
    // 列表里有导航项，确认没标到别的元素上
    expect(list.textContent).toContain("记忆 (Memory)");
    expect(list.textContent).toContain("技能 (Skills)");
  });

  it("标题行、搜索行、底部切换器都在滚动容器之外（不会被卷入）", async () => {
    stubFetch();
    const { container } = await renderSidebar();
    const list = container.querySelector(AUTOHIDE) as HTMLElement;
    const aside = container.querySelector("aside") as HTMLElement;
    const headerRow = aside.querySelector("[data-tauri-drag-region]") as HTMLElement;
    const search = aside.querySelector('input[placeholder="搜索历史..."]') as HTMLInputElement;
    const settings = aside.querySelector('button[aria-label="设置 (Settings)"]') as HTMLButtonElement;
    for (const el of [headerRow, search, settings]) {
      expect(list.contains(el)).toBe(false);
    }
    // 列表容器的布局类原样保留（只多了 ref 与 data 属性，不改布局）
    expect(list.className).toBe("flex-1 p-2 pt-0 flex flex-col gap-2 overflow-y-auto");
  });

  it("未滚动时隐藏，滚动时显示，停止后延迟隐藏", async () => {
    stubFetch();
    const { container } = await renderSidebar();
    const list = container.querySelector(AUTOHIDE) as HTMLElement;
    expect(list.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
    useFakeTimersNow();
    fireEvent.scroll(list);
    expect(list.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("true");
    advanceHideDelay(SCROLLBAR_HIDE_DELAY_MS - 1);
    expect(list.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("true");
    advanceHideDelay(1);
    expect(list.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
  });
});

describe("右侧 PreviewPanel 正文的滚动条", () => {
  it("正文区是唯一的自动隐藏滚动容器，顶栏在它之外", async () => {
    stubFetch();
    const { container, findByText } = renderPreview("md");
    await findByText("合成文档第 1 节的正文。");
    const marked = container.querySelectorAll(AUTOHIDE);
    expect(marked).toHaveLength(1);
    const content = marked[0] as HTMLElement;
    expect(content.className).toBe("flex-1 overflow-y-auto min-h-0");
    // 顶栏（文件名 + 下载 / 关闭按钮）不在滚动容器里
    const close = container.querySelector('button[title="关闭预览"]') as HTMLButtonElement;
    const download = container.querySelector('button[title="下载文件"]') as HTMLButtonElement;
    expect(content.contains(close)).toBe(false);
    expect(content.contains(download)).toBe(false);
  });

  it("未滚动时隐藏，滚动时显示，停止后延迟隐藏", async () => {
    stubFetch();
    const { container, findByText } = renderPreview("md");
    await findByText("合成文档第 1 节的正文。");
    const content = container.querySelector(AUTOHIDE) as HTMLElement;
    expect(content.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
    useFakeTimersNow();
    fireEvent.scroll(content);
    expect(content.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("true");
    advanceHideDelay(SCROLLBAR_HIDE_DELAY_MS);
    expect(content.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
  });

  it("html 预览（内容在 iframe 里）时外层容器同样带着标记，且保持隐藏", async () => {
    stubFetch("<!doctype html><html><body><p>合成页面</p></body></html>");
    const { container } = renderPreview("html");
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    const content = container.querySelector(AUTOHIDE) as HTMLElement;
    expect(content).toBeTruthy();
    expect(content.querySelector("iframe")).toBeTruthy();
    expect(content.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
  });
});
