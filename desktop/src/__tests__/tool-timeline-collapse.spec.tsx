import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ToolTimeline, type ToolStep } from "@ethan/shared/components/tool-timeline";

afterEach(cleanup);

const steps: ToolStep[] = Array.from({ length: 20 }, (_, i) => ({
  tool: "shell", args: `command-${i}`, state: "done", intent: `操作 ${i}`,
}));

describe("shared actions list bottom collapse (Web / Desktop)", () => {
  it("hides footer when collapsed, collapses from bottom and reopens from header", () => {
    render(<ToolTimeline steps={steps} />);
    const header = screen.getByRole("button", { name: /20 actions/ });
    expect(header.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: "收起操作列表" })).toBeNull();
    fireEvent.click(header);
    expect(screen.getByText(/操作 19/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "收起操作列表" }));
    expect(header.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText(/操作 19/)).toBeNull();
    fireEvent.click(header);
    expect(screen.getByText(/操作 19/)).toBeTruthy();
  });

  it("collapses only the selected action detail while leaving the list open", () => {
    render(<ToolTimeline steps={[{ ...steps[0], result_detail: "完整执行结果" }]} defaultExpanded />);
    fireEvent.click(screen.getByText("shell", { selector: ".font-mono" }));
    expect(screen.getByText("完整执行结果")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "收起操作详情" }));
    expect(screen.queryByText("完整执行结果")).toBeNull();
    expect(screen.getByRole("button", { name: "收起操作列表" })).toBeTruthy();
  });

  it("allows collapsing a running list without invoking cancellation", () => {
    render(<ToolTimeline steps={[{ ...steps[0], state: "running", id: "tool-1" }]}
      defaultExpanded onCancelTool={() => { throw new Error("must not cancel"); }} />);
    fireEvent.click(screen.getByRole("button", { name: "收起操作列表" }));
    expect(screen.getByRole("button", { name: /Running/ }).getAttribute("aria-expanded")).toBe("false");
  });
});
