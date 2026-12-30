import React from "react";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ShareMode as DesktopShare } from "../components/chat/share-mode";
import { ShareMode as WebShare } from "../../../web/components/chat/share-mode";
import { CodeBlock } from "@ethan/shared/components/code-block";
import { PlainCodeBlock } from "@ethan/shared/components/plain-code-block";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(), isTauri: () => false }));
vi.mock("html-to-image", () => ({ toPng: vi.fn(async () => "data:image/png;base64,aGk=") }));
vi.mock("../components/chat/a2ui-card", () => ({ A2uiCard: () => null }));
vi.mock("../../../web/components/chat/a2ui-card", () => ({ A2uiCard: () => null }));
vi.mock("@ethan/shared/components/share-markdown-editor", () => ({
  ShareMarkdownEditor: ({ value }: { value: string }) => <div>{value}</div>,
}));

afterEach(() => {
  cleanup();
});

const SYNTHETIC_MD = [
  "# 发布检查清单",
  "",
  "包含 **加粗**、*斜体*、`inline()`、a_b_c、foo_bar_baz 与 [示例](https://example.com)。",
  "",
  "- 列表项一",
  "",
  "> 引用提示",
  "",
  "```typescript",
  "export function formatShareTitle(name: string): string { return name; }",
  "```",
  "",
  "| 项目 | 状态 |",
  "| --- | --- |",
  "| 构建 |",
  "| 测试 | 通过 | 额外列 |",
].join("\n");

for (const [name, Component] of [["Web", WebShare], ["Desktop", DesktopShare]] as const) {
  describe(`${name} ShareMode real markdown rendering`, () => {
    it("renders semantic HTML, wraps code blocks in share mode, and preserves snake_case", () => {
      const { container } = render(
        <Component
          open
          messages={[{ role: "assistant", content: SYNTHETIC_MD } as never]}
          defaultSelectedKey="idx:0"
          onClose={vi.fn()}
        />,
      );
      const prose = container.querySelector(".share-prose");
      expect(prose).not.toBeNull();
      expect(prose!.querySelector("h1")?.textContent).toBe("发布检查清单");
      expect(prose!.querySelector("strong")?.textContent).toBe("加粗");
      expect(prose!.querySelector("em")?.textContent).toBe("斜体");
      expect(prose!.querySelector("code")?.textContent).toBe("inline()");
      expect(prose!.querySelector("a")?.getAttribute("href")).toBe("https://example.com");
      expect(prose!.querySelector("ul li")?.textContent).toBe("列表项一");
      expect(prose!.querySelector("blockquote")?.textContent).toContain("引用提示");
      expect(prose!.querySelector("table th")?.textContent).toBe("项目");
      expect(prose!.textContent).toContain("a_b_c");
      expect(prose!.textContent).toContain("foo_bar_baz");
      expect(prose!.textContent).not.toContain("**");
      expect(prose!.textContent).not.toContain("# 发布检查清单");

      const codePre = prose!.querySelector("pre");
      expect(codePre).not.toBeNull();
      expect(codePre!.style.whiteSpace).toBe("pre-wrap");
      expect(codePre!.style.overflowX).toBe("hidden");
    });

    it("preserves snake_case and lone asterisks in mobile selector snippets", () => {
      render(
        <Component
          open
          messages={[
            {
              role: "assistant",
              content: "保留 a_b_c 与 foo_bar_baz 和 2 * 3，去掉 _斜体_ 与 **粗体**",
            } as never,
          ]}
          defaultSelectedKey="idx:0"
          onClose={vi.fn()}
        />,
      );
      fireEvent.click(screen.getByText("选择消息"));
      expect(screen.getByText("保留 a_b_c 与 foo_bar_baz 和 2 * 3，去掉 斜体 与 粗体")).toBeTruthy();
    });

    it("handles empty content and unclosed code fence gracefully", () => {
      const { container } = render(
        <Component
          open
          messages={[
            { role: "assistant", content: "" } as never,
            { role: "assistant", content: "```ts\nconst x = 1" } as never,
          ]}
          defaultSelectedKey="idx:1"
          onClose={vi.fn()}
        />,
      );
      const prose = container.querySelector(".share-prose");
      expect(prose).not.toBeNull();
      expect(prose!.querySelector("pre")?.style.whiteSpace).toBe("pre-wrap");
      expect(prose!.textContent).toContain("const x = 1");
    });
  });
}

describe("CodeBlock and PlainCodeBlock wrap behavior inside vs outside .share-prose", () => {
  it("keeps horizontal scroll in normal chat and forces wrap inside .share-prose", () => {
    const { container: normalContainer } = render(
      <div>
        <CodeBlock language="ts" code="const longLine = 1;" />
        <PlainCodeBlock code="plain long line" />
      </div>,
    );
    const normalPres = normalContainer.querySelectorAll("pre");
    expect(normalPres[0].style.whiteSpace).toBe("pre");
    expect(normalPres[0].style.overflowX).toBe("auto");
    expect(normalPres[1].style.whiteSpace).toBe("pre");
    expect(normalPres[1].style.overflowX).toBe("auto");

    cleanup();

    const { container: shareContainer } = render(
      <div className="share-prose">
        <CodeBlock language="ts" code="const longLine = 1;" />
        <PlainCodeBlock code="plain long line" />
      </div>,
    );
    const sharePres = shareContainer.querySelectorAll("pre");
    expect(sharePres[0].style.whiteSpace).toBe("pre-wrap");
    expect(sharePres[0].style.overflowX).toBe("hidden");
    expect(sharePres[1].style.whiteSpace).toBe("pre-wrap");
    expect(sharePres[1].style.overflowX).toBe("hidden");
  });
});
