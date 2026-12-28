import { useEffect, type ComponentType } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { Sidebar as DesktopSidebar } from "@/components/Sidebar";
import { SidebarContext } from "@/components/layout-shell";
import { PreviewPanel as DesktopPreviewPanel } from "@/components/preview-panel/preview-panel";
import { PreviewProvider as DesktopPreviewProvider, usePreview as useDesktopPreview, type PreviewFile } from "@/components/preview-panel/preview-context";
import { SCROLLBAR_HIDE_DELAY_MS, SCROLLBAR_VISIBLE_ATTR } from "@ethan/shared/lib/scrollbar-autohide";

// Web 与 Desktop 的左右两个滚动容器都接上了自动隐藏（两端共用
// @ethan/shared/lib/scrollbar-autohide 这一份实现）：
//   - 左侧：Sidebar 的会话 / 导航列表（标题行、搜索行、底部切换器都在它之外）
//   - 右侧：PreviewPanel 的正文区（顶栏在它之外）
//
// 这里对两端各渲染真实组件、用合成数据（stub fetch，不接任何真实服务），断言
// 「带 data-scrollbar-autohide 的元素恰好是那一个滚动容器」，并且滚动时显隐属性
// 真的会翻转。以后有人改了某一端的容器结构、或把标记挪到了别的元素上，测试会
// 立刻发现 —— 只接一端而漏掉另一端的情况也会被发现。

// Web 组件走相对路径动态引入（与仓库里其它双端测试一致）。
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat/new",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/image", () => ({ default: () => null }));
// 同一个包可能经另一个说明符路径被解析到；两条路径都要 mock 全，
// 否则哪个 mock 生效会取决于加载时序（见 scheduled-session-sidebar 的间歇失败）。
vi.mock("../../../web/node_modules/next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat/new",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("../../../web/node_modules/next/image", () => ({ default: () => null }));
// Web 侧栏经 "@/app/layout-shell" 取 useSidebar；桌面端侧栏用的是 "@/components/layout-shell"
// 里真实的 SidebarContext（下面渲染时要包 Provider），所以这一条必须保留原有导出。
vi.mock("@/components/layout-shell", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/components/layout-shell")>(),
  useSidebar: () => ({ setSidebarOpen: vi.fn() }),
}));
vi.mock("@/app/layout-shell", () => ({ useSidebar: () => ({ setSidebarOpen: vi.fn() }) }));
vi.mock("@/lib/use-server-health", () => ({ useServerHealth: () => ({ status: "ok", version: "synthetic", agent_name: "Ethan", latencyMs: 1, lastCheck: 1 }) }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: async () => "test" }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: vi.fn() }));

// Web 组件用「运行时路径 + 动态 import」引入（与仓库里其它双端测试一致）：
// 静态 import 会让 tsc 顺着把 web/ 源码纳入 desktop 的类型检查，而 desktop 的
// 路径映射里没有 web 的 "@/*"，会报出与本次改动无关的错误。
const webModule = async <T extends object>(relPath: string): Promise<T> =>
  (await import(/* @vite-ignore */ new URL(relPath, import.meta.url).pathname)) as T;
const { Sidebar: WebSidebar } = await webModule<{ Sidebar: ComponentType }>("../../../web/components/sidebar.tsx");
const { PreviewPanel: WebPreviewPanel } = await webModule<{ PreviewPanel: ComponentType }>("../../../web/components/preview-panel/preview-panel.tsx");
const { PreviewProvider: WebPreviewProvider, usePreview: useWebPreview } = await webModule<{
  PreviewProvider: ComponentType<{ children: React.ReactNode }>;
  usePreview: () => { open: (file: PreviewFile) => void };
}>("../../../web/components/preview-panel/preview-context.tsx");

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

/** 一端的组件集合：由下面的 CLIENTS 提供，断言对两端完全相同。 */
interface ClientParts {
  Sidebar: ComponentType;
  /** Desktop 的 Sidebar 需要 SidebarContext；Web 的不需要，包一层空操作。 */
  wrapSidebar: (node: React.ReactNode) => React.ReactNode;
  PreviewPanel: ComponentType;
  PreviewProvider: ComponentType<{ children: React.ReactNode }>;
  usePreview: () => { open: (file: PreviewFile) => void };
  /** 侧栏标题行的选择器：两端用于「标题行在滚动容器之外」的检查。 */
  headerRowSelector: string;
}

const CLIENTS: Array<[name: string, parts: ClientParts]> = [
  ["Desktop", {
    Sidebar: DesktopSidebar,
    wrapSidebar: (node) => (
      <MemoryRouter>
        <SidebarContext.Provider value={{ sidebarOpen: true, setSidebarOpen: () => {} }}>{node}</SidebarContext.Provider>
      </MemoryRouter>
    ),
    PreviewPanel: DesktopPreviewPanel,
    PreviewProvider: DesktopPreviewProvider,
    usePreview: useDesktopPreview,
    headerRowSelector: "[data-tauri-drag-region]",
  }],
  ["Web", {
    Sidebar: WebSidebar,
    wrapSidebar: (node) => node,
    PreviewPanel: WebPreviewPanel,
    PreviewProvider: WebPreviewProvider,
    usePreview: useWebPreview,
    headerRowSelector: "h1",
  }],
];

for (const [name, parts] of CLIENTS) {
  async function renderSidebar() {
    const view = render(parts.wrapSidebar(<parts.Sidebar />) as React.ReactElement);
    // 侧栏挂载后会拉一轮数据，等状态落定
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    return view;
  }

  /** 挂载后打开一个合成文件的预览。 */
  function OpenOnMount({ file }: { file: PreviewFile }) {
    const { open } = parts.usePreview();
    useEffect(() => { open(file); }, [open, file]);
    return null;
  }

  function renderPreview(kind: "md" | "html") {
    const file: PreviewFile = { path: "/synthetic/doc", filename: "合成文档", kind };
    return render(
      <parts.PreviewProvider>
        <OpenOnMount file={file} />
        <parts.PreviewPanel />
      </parts.PreviewProvider>,
    );
  }

  /**
   * 切到假定时器（在触发滚动**之前**调用），之后再用 advanceHideDelay 推进时间。
   *
   * 两个时机约束：
   *   - 必须等 findByText 这类异步等待返回之后再切：它们靠真实定时器轮询，
   *     提前切会让它们永远等不到（整组用例超时）；
   *   - 必须在 fireEvent.scroll 之前切：滚动时排下的隐藏定时器用的是当时的 setTimeout，
   *     滚动后才切的话，那个真实定时器不会被假时钟接管，推进时间也触发不了它。
   */
  const useFakeTimersNow = () => { vi.useFakeTimers(); };
  const advanceHideDelay = (ms: number) => { act(() => { vi.advanceTimersByTime(ms); }); };

  describe(`${name} 左侧 Sidebar 列表的滚动条`, () => {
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
      const headerRow = aside.querySelector(parts.headerRowSelector) as HTMLElement;
      const search = aside.querySelector('input[placeholder="搜索历史..."]') as HTMLInputElement;
      const settings = aside.querySelector('button[aria-label="设置 (Settings)"]') as HTMLButtonElement;
      for (const el of [headerRow, search, settings]) {
        expect(el, `应能在侧栏里找到 ${el?.tagName ?? "元素"}`).toBeTruthy();
        expect(list.contains(el)).toBe(false);
      }
      // 短窗口中列表先缩小并滚动，标题和底部入口不参与压缩。
      expect(list).toHaveClass("min-h-0", "flex-1", "overflow-y-auto");
      expect(aside.firstElementChild).toHaveClass("shrink-0");
      expect(settings.parentElement).toHaveClass("shrink-0");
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

  describe(`${name} 右侧 PreviewPanel 正文的滚动条`, () => {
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

    it("html 预览在 sandbox iframe 内滚动：外层容器带着标记但不可滚动、保持隐藏，iframe 隔离未被放宽", async () => {
      stubFetch("<!doctype html><html><body><p>合成页面</p></body></html>");
      const { container } = renderPreview("html");
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
      const content = container.querySelector(AUTOHIDE) as HTMLElement;
      expect(content).toBeTruthy();
      const iframe = content.querySelector("iframe") as HTMLIFrameElement;
      expect(iframe).toBeTruthy();
      // 隔离原样保留：仍是沙箱 iframe，只允许脚本，不注入任何样式
      expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
      expect(iframe.getAttribute("srcdoc")).toContain("Content-Security-Policy");
      expect(iframe.getAttribute("srcdoc")).not.toContain("data-scrollbar-autohide");
      // 外层规则覆盖不到 iframe 内部：标记只在外层容器上，iframe 文档里没有
      expect(iframe.getAttribute("srcdoc")).not.toContain("scrollbar");
      // 外层容器自身不可滚动（内容在 iframe 里），滑块保持隐藏
      expect(content.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
      expect(content.scrollHeight >= content.clientHeight).toBe(true);
    });
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
