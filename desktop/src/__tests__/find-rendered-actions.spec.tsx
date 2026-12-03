import { render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { ConversationFindContext } from "@ethan/shared/chat/conversation-find";
import { findRenderedText } from "@ethan/shared/chat/find-dom";
import { ToolTimeline } from "@ethan/shared/components/tool-timeline";

afterEach(cleanup);
it("retains original actions/cards and searches parameters, result details and thought, restoring collapse on close", () => {
  const steps = [{ tool: "shell", state: "done" as const, args: '{"needleParam":1}', thought: "**needleThought**", result_detail: "needleResult" }];
  const content = (finding: boolean) => <ConversationFindContext.Provider value={finding}><div data-msg-idx="0">
    <p>正文 needleBody</p><details open><summary>思考</summary><p>needleVisibleThought</p></details>
    <ToolTimeline steps={steps} />
    <article><h3>needleCardTitle</h3><a href="https://example.com">needleCardLink</a></article>
  </div></ConversationFindContext.Provider>;
  const { container, rerender } = render(content(false));
  expect(findRenderedText(container, "needleResult")).toHaveLength(0);
  rerender(content(true));
  for (const query of ["needleParam", "needleThought", "needleResult", "needleBody", "needleVisibleThought", "needleCardTitle", "needleCardLink"]) {
    expect(findRenderedText(container, query).some(m => m.range.toString() === query)).toBe(true);
  }
  expect(container.querySelector("strong")?.textContent).toBe("needleThought");
  expect(screen.getByRole("link", { name: "needleCardLink" })).toHaveAttribute("href", "https://example.com");
  rerender(content(false));
  expect(findRenderedText(container, "needleResult")).toHaveLength(0);
  expect(screen.getByRole("link", { name: "needleCardLink" })).toBeInTheDocument();
});
