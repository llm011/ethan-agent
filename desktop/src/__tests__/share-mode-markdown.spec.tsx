import React from "react";
import { render, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ShareMode as DesktopShare } from "../components/chat/share-mode";
import { ShareMode as WebShare } from "../../../web/components/chat/share-mode";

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
  "包含 **加粗**、*斜体*、`inline()` 与 [示例](https://example.com)。",
  "",
  "- 列表项一",
  "",
  "> 引用提示",
  "",
  "| 项目 | 状态 |",
  "| --- | --- |",
  "| 构建 | 通过 |",
].join("\n");

for (const [name, Component] of [["Web", WebShare], ["Desktop", DesktopShare]] as const) {
  describe(`${name} ShareMode real markdown rendering`, () => {
    it("renders semantic HTML for headings, bold, lists, quotes, code, links and tables", () => {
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
      expect(prose!.textContent).not.toContain("**");
      expect(prose!.textContent).not.toContain("# 发布检查清单");
    });
  });
}
