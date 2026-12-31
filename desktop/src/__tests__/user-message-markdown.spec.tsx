import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, cleanup } from "@testing-library/react";
import { MessageBubble as DesktopBubble } from "@/components/chat/message-bubble";
import { MessageBubble as WebBubble } from "../../../web/components/chat/message-bubble";
import { USER_IDENTITY_CACHE_KEY } from "@ethan/shared/chat/use-user-identity";
import { deleteCache } from "@ethan/shared/lib/local-cache";
import type { Message } from "@ethan/shared/chat/types";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchUserIdentity: vi.fn().mockResolvedValue({ user_id: "", display_name: "", avatar_url: "" }),
    fetchMessageIntermediate: vi.fn().mockResolvedValue(""),
    fetchToolRaw: vi.fn().mockResolvedValue({}),
  };
});

vi.mock("../../../web/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../web/lib/api")>();
  return {
    ...actual,
    fetchUserIdentity: vi.fn().mockResolvedValue({ user_id: "", display_name: "", avatar_url: "" }),
  };
});

vi.mock("../../../web/lib/api-sessions", () => ({
  fetchMessageIntermediate: vi.fn().mockResolvedValue(""),
  fetchToolRaw: vi.fn().mockResolvedValue({}),
}));

beforeEach(() => {
  deleteCache(USER_IDENTITY_CACHE_KEY);
});

afterEach(() => {
  cleanup();
});

for (const [name, Bubble] of [["Web", WebBubble], ["Desktop", DesktopBubble]] as const) {
  describe(`${name} MessageBubble user markdown rendering`, () => {
    it("renders pasted numbered list with paragraphs and unescapes backslash-escaped underscores", () => {
      const content = [
        "4. 勾选完成 / 取消完成 (PATCH)",
        "",
        '    完成：PATCH /api/demo-tasks/{id} Body: {"done": true}',
        "",
        '    取消完成：PATCH /api/demo-tasks/{id} Body: {"done": false}',
        "",
        "    服务端会自动维护 completed\\_at。",
        "",
        "5. 删除 (DELETE)",
      ].join("\n");

      const { container } = render(
        <Bubble msg={{ id: 1, role: "user", content } as Message} isStreaming={false} isLast />,
      );

      const prose = container.querySelector(".prose");
      expect(prose).not.toBeNull();
      expect(prose!.querySelector("ol")?.getAttribute("start")).toBe("4");
      expect(prose!.querySelectorAll("ol > li")).toHaveLength(2);
      expect(prose!.textContent).toContain("completed_at");
      expect(prose!.textContent).not.toContain("completed\\_at");
    });

    it("preserves single newlines in user messages via remark-breaks while leaving assistant soft breaks untouched", () => {
      const userView = render(
        <Bubble
          msg={{ id: 2, role: "user", content: "第一行\n第二行\n第三行" } as Message}
          isStreaming={false}
          isLast
        />,
      );
      expect(userView.container.querySelectorAll(".prose br")).toHaveLength(2);
      cleanup();

      const assistantView = render(
        <Bubble
          msg={{ id: 3, role: "assistant", content: "第一行\n第二行" } as Message}
          isStreaming={false}
          isLast
        />,
      );
      expect(assistantView.container.querySelectorAll(".prose br")).toHaveLength(0);
    });

    it("preserves snake_case, fenced code blocks, and auto-links URLs", () => {
      const content = [
        "保留 foo_bar_baz，参考 https://example.com/docs",
        "",
        "```json",
        '{"completed_at": "2026-01-01"}',
        "```",
      ].join("\n");

      const { container } = render(
        <Bubble msg={{ id: 4, role: "user", content } as Message} isStreaming={false} isLast />,
      );

      expect(container.textContent).toContain("foo_bar_baz");
      expect(container.textContent).toContain('"completed_at"');
      const link = container.querySelector('a[href="https://example.com/docs"]');
      expect(link).not.toBeNull();
      expect(link!.className).toContain("break-all");
      expect(container.querySelector(".prose")?.className).toContain("min-w-0");
    });
  });
}
