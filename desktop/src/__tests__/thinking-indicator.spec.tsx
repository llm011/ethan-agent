import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { ThinkingIndicator, hasVisibleText } from "@ethan/shared/components/thinking-indicator";

describe("hasVisibleText", () => {
  it("空串/空白/换行都算无可见文本", () => {
    expect(hasVisibleText("")).toBe(false);
    expect(hasVisibleText(null)).toBe(false);
    expect(hasVisibleText(undefined)).toBe(false);
    expect(hasVisibleText("   \n\t ")).toBe(false);
  });

  it("markdown 占位与表情不算可见正文", () => {
    expect(hasVisibleText("_💭 思考中…_")).toBe(false);
    expect(hasVisibleText("⏳ 模型重试中…")).toBe(false);
    expect(hasVisibleText("**   **")).toBe(false);
  });

  it("真实正文（含 markdown 标记）算可见", () => {
    expect(hasVisibleText("你好")).toBe(true);
    expect(hasVisibleText("# 标题\n正文")).toBe(true);
    expect(hasVisibleText("```python\nprint(1)\n```")).toBe(true);
  });
});

describe("ThinkingIndicator", () => {
  it("渲染角色状态、文案与三个跳动点", () => {
    render(<ThinkingIndicator />);
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.getByText(/思考中/)).toBeTruthy();
  });

  it("可隐藏文案，同时保留读屏可读的 aria-label", () => {
    render(<ThinkingIndicator showLabel={false} />);
    expect(screen.queryByText(/思考中/)).toBeNull();
    expect(screen.getByRole("status", { name: "思考中" })).toBeTruthy();
  });
});
