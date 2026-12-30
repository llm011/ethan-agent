import React from "react";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ShareMode as DesktopShare } from "../components/chat/share-mode";
import { ShareMode as WebShare } from "../../../web/components/chat/share-mode";
import { copyPngToBrowserClipboard, pngDataUrlToBlob } from "@ethan/shared/lib/image-clipboard";

const mocks = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => false), toPng: vi.fn(async () => "data:image/png;base64,aGk=") }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke, isTauri: mocks.isTauri }));
vi.mock("html-to-image", () => ({ toPng: mocks.toPng }));
vi.mock("../components/chat/markdown", () => ({ MarkdownContent: ({ content }: { content: string }) => <p>{content}</p> }));
vi.mock("../../../web/components/chat/markdown", () => ({ MarkdownContent: ({ content }: { content: string }) => <p>{content}</p> }));
vi.mock("../components/chat/a2ui-card", () => ({ A2uiCard: () => null }));
vi.mock("../../../web/components/chat/a2ui-card", () => ({ A2uiCard: () => null }));
vi.mock("@ethan/shared/components/share-markdown-editor", () => ({ ShareMarkdownEditor: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => <input aria-label="可视化编辑" value={value} onChange={(e) => onChange(e.target.value)} /> }));

afterEach(() => { cleanup(); vi.clearAllMocks(); mocks.isTauri.mockReturnValue(false); vi.unstubAllGlobals(); });

for (const [name, Component] of [["Web", WebShare], ["Desktop", DesktopShare]] as const) {
  describe(name, () => {
    const props = { open: true, messages: [{ role: "assistant", content: "正文", created_at: 1700000000 }, { role: "assistant", content: "第二条" }], defaultSelectedKey: "idx:1", onClose: vi.fn() } as React.ComponentProps<typeof Component>;
    it("defaults to bounded adaptive width and hides role plus attribution", () => {
      const { container } = render(<Component {...props} />);
      const card = container.querySelector<HTMLElement>(".share-card")!;
      expect(card.style.width).toBe("100%");
      expect(card.style.maxWidth).toBe("100%");
      fireEvent.click(screen.getByText("超宽"));
      expect(card.style.width).toBe("1200px");
      expect(card.style.maxWidth).toBe("100%");
      fireEvent.click(screen.getByText("显示角色与时间"));
      expect(card.querySelector(".share-role")).toBeNull();
      expect(card.querySelector(".share-time")).toBeNull();
      expect(card.querySelector(".share-foot")).toBeNull();
    });
    it("finishes editing when switching to cards only and keeps the edited draft", async () => {
      const withCard = { ...props, messages: [{ ...props.messages[1], a2ui: [{ surfaceId: "test" }] }], defaultSelectedKey: "idx:0" } as React.ComponentProps<typeof Component>;
      render(<Component {...withCard} />);
      fireEvent.click(screen.getByTitle("编辑文字"));
      fireEvent.change(screen.getByLabelText("可视化编辑"), { target: { value: "保留修改" } });
      expect(screen.getByText("生成图片")).toBeDisabled();
      fireEvent.click(screen.getByText("只分享卡片"));
      await waitFor(() => expect(screen.getByText("生成图片")).not.toBeDisabled());
      fireEvent.click(screen.getByText("只分享卡片"));
      expect(screen.getByText("保留修改")).toBeTruthy();
      expect(screen.queryByLabelText("可视化编辑")).toBeNull();
    });
    it("disables inapplicable options while sharing cards only", async () => {
      const withCard = { ...props, messages: [{ ...props.messages[1], a2ui: [{ surfaceId: "test" }] }], defaultSelectedKey: "idx:0" } as React.ComponentProps<typeof Component>;
      render(<Component {...withCard} />);
      const meta = screen.getByRole("checkbox", { name: "显示角色与时间" });
      const stats = screen.getByRole("checkbox", { name: "显示模型与耗时" });
      const cards = screen.getByRole("checkbox", { name: "包含卡片" });
      expect(meta).not.toHaveAttribute("data-disabled");
      expect(cards).not.toHaveAttribute("data-disabled");

      fireEvent.click(screen.getByText("只分享卡片"));
      // 只分享卡片时，角色时间、模型耗时、包含卡片都不适用，必须置灰且不可切换
      for (const option of [meta, stats, cards]) {
        expect(option).toHaveAttribute("data-disabled", "");
        expect(option.closest("label")?.className).toContain("opacity-40");
      }

      fireEvent.click(screen.getByText("只分享卡片"));
      for (const option of [meta, stats, cards]) {
        expect(option).not.toHaveAttribute("data-disabled");
        // 置灰样式也要恢复，不能只恢复可点击
        expect(option.closest("label")?.className).not.toContain("opacity-40");
      }
    });
    it("keeps the user's previous choices when toggling cards only", async () => {
      const withCard = { ...props, messages: [{ ...props.messages[1], a2ui: [{ surfaceId: "test" }] }], defaultSelectedKey: "idx:0" } as React.ComponentProps<typeof Component>;
      render(<Component {...withCard} />);
      const meta = screen.getByRole("checkbox", { name: "显示角色与时间" });
      const stats = screen.getByRole("checkbox", { name: "显示模型与耗时" });
      // 用户先取消这两项
      fireEvent.click(meta);
      fireEvent.click(stats);
      expect(meta).toHaveAttribute("aria-checked", "false");
      expect(stats).toHaveAttribute("aria-checked", "false");

      fireEvent.click(screen.getByText("只分享卡片"));
      fireEvent.click(screen.getByText("只分享卡片"));
      // 进出只分享卡片一轮后，用户之前的选择必须保留
      expect(meta).toHaveAttribute("aria-checked", "false");
      expect(stats).toHaveAttribute("aria-checked", "false");
    });
    it("zeroes the centering margin when exporting so the card is not clipped", async () => {
      render(<Component {...props} />);
      fireEvent.click(screen.getByText("生成图片"));
      await screen.findByText("复制图片");
      expect(mocks.toPng).toHaveBeenCalledTimes(1);
      // 卡片用 mx-auto 居中，固定宽度档位下有左右 margin。导出库会把它画进画布，
      // 导致整张卡片右移、右侧被裁。必须在导出参数里归零。
      const options = (mocks.toPng.mock.calls[0] as unknown as [unknown, { style?: unknown }])[1];
      expect(options.style).toEqual({ margin: "0" });
    });
    it("cannot enter editing while image generation is waiting for fonts", async () => {
      let ready!: () => void;
      const original = Object.getOwnPropertyDescriptor(document, "fonts");
      Object.defineProperty(document, "fonts", { configurable: true, value: { ready: new Promise<void>((resolve) => { ready = resolve; }) } });
      try {
        render(<Component {...props} />);
        fireEvent.click(screen.getByText("生成图片"));
        expect(screen.getByTitle("编辑文字")).toBeDisabled();
        fireEvent.click(screen.getByTitle("编辑文字"));
        expect(screen.queryByLabelText("可视化编辑")).toBeNull();
        ready();
        await screen.findByText("复制图片");
        expect(screen.getByTitle("编辑文字")).not.toBeDisabled();
      } finally {
        if (original) Object.defineProperty(document, "fonts", original);
        else Reflect.deleteProperty(document, "fonts");
      }
    });
    it("edits an ID-less selected message without changing its original, invalidates old images", async () => {
      render(<Component {...props} />);
      fireEvent.click(screen.getByText("生成图片"));
      await screen.findByText("复制图片");
      fireEvent.click(screen.getByTitle("编辑文字"));
      fireEvent.change(screen.getByLabelText("可视化编辑"), { target: { value: "修改后" } });
      expect(screen.queryByText("复制图片")).toBeNull();
      expect(props.messages[1].content).toBe("第二条");
      expect((screen.getByText("生成图片") as HTMLButtonElement).disabled).toBe(true);
      fireEvent.click(screen.getByTitle("完成编辑"));
      expect(screen.getByText("修改后")).toBeTruthy();
      fireEvent.click(screen.getByText("生成图片"));
      await screen.findByText("复制图片");
      fireEvent.click(screen.getByText("显示模型与耗时"));
      await waitFor(() => expect(screen.queryByText("复制图片")).toBeNull());
    });
    it("toggles mobile message selector and strips markdown markers in snippets", () => {
      const mdProps = {
        ...props,
        messages: [
          { role: "user", content: "## 问题\n请看 **详情**", created_at: 1700000000 },
          { role: "assistant", content: "# 结论\n使用 `code()` 和 [文档](https://example.com)", created_at: 1700000005 },
        ],
      } as React.ComponentProps<typeof Component>;
      render(<Component {...mdProps} />);
      const toggle = screen.getByText("选择消息");
      fireEvent.click(toggle);
      expect(screen.getByText("收起选择")).toBeTruthy();
      expect(screen.getByText("问题 请看 详情")).toBeTruthy();
      expect(screen.getByText("结论 使用 code() 和 文档")).toBeTruthy();
      fireEvent.click(screen.getByText("收起选择"));
      expect(screen.getByText("选择消息")).toBeTruthy();
    });
  });
}

it("uses the native desktop command instead of browser clipboard", async () => {
  mocks.isTauri.mockReturnValue(true);
  mocks.invoke.mockResolvedValue(undefined);
  render(<DesktopShare open messages={[{ role: "assistant", content: "正文" } as never]} defaultSelectedKey="idx:0" onClose={() => {}} />);
  fireEvent.click(screen.getByText("生成图片"));
  fireEvent.click(await screen.findByText("复制图片"));
  await screen.findByText("已复制");
  expect(mocks.invoke).toHaveBeenCalledWith("copy_share_image", { dataUrl: "data:image/png;base64,aGk=" });
});

it("only saves on request and displays the real path with a reveal action", async () => {
  mocks.isTauri.mockReturnValue(true);
  const path = "/Users/example/Pictures/Ethan/test.png";
  mocks.invoke.mockResolvedValue(path);
  render(<DesktopShare open messages={[{ role: "assistant", content: "正文" } as never]} defaultSelectedKey="idx:0" onClose={() => {}} />);
  expect(screen.getByText(/生成只预览/)).toBeTruthy();
  fireEvent.click(screen.getByText("生成图片"));
  await screen.findByText("保存图片");
  expect(mocks.invoke).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("保存图片"));
  await screen.findByText(`已保存到 ${path}`);
  fireEvent.click(screen.getByText("在文件夹中显示"));
  expect(mocks.invoke).toHaveBeenCalledWith("reveal_item_in_dir", { path });
});

it("calls browser clipboard synchronously without fetch", async () => {
  const write = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { write } });
  vi.stubGlobal("ClipboardItem", class { constructor(public data: unknown) {} });
  const pending = copyPngToBrowserClipboard("data:image/png;base64,aGk=");
  expect(write).toHaveBeenCalledTimes(1);
  await pending;
  expect(pngDataUrlToBlob("data:image/png;base64,aGk=").type).toBe("image/png");
  expect(() => pngDataUrlToBlob("data:text/html;base64,aGk=")).toThrow();
});

it("reports unsupported browser clipboard", async () => {
  vi.stubGlobal("ClipboardItem", undefined);
  await expect(copyPngToBrowserClipboard("data:image/png;base64,aGk=")).rejects.toThrow("HTTPS");
});
