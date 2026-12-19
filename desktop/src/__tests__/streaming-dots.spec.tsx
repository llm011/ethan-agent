import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MessageBubble as DesktopBubble } from "@/components/chat/message-bubble";
import { MessageBubble as WebBubble } from "../../../web/components/chat/message-bubble";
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

const streamingMsg = { id: 1, role: "assistant", content: "正在生成正文", created_at: 1700000000 } as Message;
const emptyStreamingMsg = { id: 2, role: "assistant", content: "_💭 思考中…_", created_at: 1700000000 } as Message;

for (const [name, Bubble] of [["Desktop", DesktopBubble], ["Web", WebBubble]] as const) {
  describe(`${name} 流式加载指示器`, () => {
    it("已有正文时显示三个点，位于时间/元信息行上方，且不再渲染竖光标", () => {
      const { container } = render(<Bubble msg={streamingMsg} isStreaming isLast />);
      const status = screen.getByRole("status", { name: "正在生成" });
      const dots = status.querySelectorAll(".animate-bounce");
      expect(dots.length).toBe(3);
      expect(screen.queryByText(/思考中/)).toBeNull();

      const metaRow = Array.from(container.querySelectorAll("div")).find(
        (el) => el.className.includes("tabular-nums") && el.textContent?.match(/2023-11-1/),
      );
      expect(metaRow).toBeTruthy();
      // 三点在元信息行（时间那一行）之前
      expect(
        status.compareDocumentPosition(metaRow!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      // 旧的单根脉冲竖光标已移除
      expect(container.querySelector(".w-1\\.5.h-4.animate-pulse")).toBeNull();
    });

    it("还没有可见正文时仍显示三点+思考中", () => {
      render(<Bubble msg={emptyStreamingMsg} isStreaming isLast />);
      const status = screen.getByRole("status");
      expect(status.querySelectorAll(".animate-bounce").length).toBe(3);
      expect(screen.getByText(/思考中/)).toBeTruthy();
    });

    it("非流式不显示三点", () => {
      render(<Bubble msg={streamingMsg} isStreaming={false} isLast />);
      expect(screen.queryByRole("status")).toBeNull();
    });
  });
}
