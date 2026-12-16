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

const streamingMsg = { id: 1, role: "assistant", content: "在生成中", created_at: 1700000000 } as Message;

for (const [name, Bubble] of [["Desktop", DesktopBubble], ["Web", WebBubble]] as const) {
  describe(`${name} 补充信息入口位置与样式`, () => {
    it("流式最后一条时，补充信息 chip 位于底部元信息行内（与模型/时间同一 flex 行）", () => {
      const { container } = render(
        <Bubble msg={streamingMsg} isStreaming isLast onInject={vi.fn()} />,
      );
      const chip = screen.getByRole("button", { name: /补充信息/ });
      expect(chip.className).toContain("rounded-full");
      expect(chip.className).toContain("border-primary/25");
      // chip 不在气泡正文里独立一行，而是与底部元信息（时间）同一个 flex 容器
      const metaRow = Array.from(container.querySelectorAll("div")).find(
        (el) => el.className.includes("tabular-nums") && el.contains(chip),
      );
      expect(metaRow).toBeTruthy();
      expect(metaRow!.textContent).toMatch(/2023-11-1|2023-11-15/);
    });

    it("非流式或非最后一条不显示补充信息入口", () => {
      render(<Bubble msg={streamingMsg} isStreaming={false} isLast onInject={vi.fn()} />);
      expect(screen.queryByRole("button", { name: /补充信息/ })).toBeNull();
    });
  });
}
