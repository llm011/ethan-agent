import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { RadioGroup, RadioGroupItem } from "@ethan/shared/ui/radio-group";

afterEach(cleanup);

const OPTIONS = [
  { value: "internal", label: "内建接口" },
  { value: "mcp", label: "官方 MCP" },
];

function Harness({
  initial = "internal",
  disabled = false,
  onValueChange,
}: {
  initial?: string;
  disabled?: boolean;
  onValueChange?: (value: string) => void;
}) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <RadioGroup
        aria-label="接入方式"
        value={value}
        disabled={disabled}
        onValueChange={(next) => {
          setValue(next);
          onValueChange?.(next);
        }}
      >
        {OPTIONS.map((opt) => (
          <RadioGroupItem key={opt.value} value={opt.value} label={opt.label} />
        ))}
      </RadioGroup>
      <span data-testid="state">{value}</span>
    </>
  );
}

describe("Prism RadioGroup 共享原语", () => {
  it("渲染 radiogroup / radio 角色与 aria-checked，受控 onValueChange 反馈新值", () => {
    const onValueChange = vi.fn();
    render(<Harness onValueChange={onValueChange} />);
    const group = screen.getByRole("radiogroup", { name: "接入方式" });
    expect(group).toHaveAttribute("data-slot", "radio-group");
    expect(group.className).toContain("prism-radio-group");

    const internal = screen.getByRole("radio", { name: "内建接口" });
    const mcp = screen.getByRole("radio", { name: "官方 MCP" });
    expect(internal).toHaveAttribute("aria-checked", "true");
    expect(mcp).toHaveAttribute("aria-checked", "false");

    fireEvent.click(mcp);
    expect(onValueChange).toHaveBeenCalledWith("mcp");
    expect(screen.getByTestId("state").textContent).toBe("mcp");
    expect(screen.getByRole("radio", { name: "官方 MCP" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "内建接口" })).toHaveAttribute("aria-checked", "false");
  });

  it("点击 label 文字也能切换", () => {
    const onValueChange = vi.fn();
    render(<Harness onValueChange={onValueChange} />);
    fireEvent.click(screen.getByText("官方 MCP"));
    expect(onValueChange).toHaveBeenCalledWith("mcp");
    expect(screen.getByTestId("state").textContent).toBe("mcp");
  });

  it("键盘方向键在选项间移动并选中，Tab 只落在当前选中项", async () => {
    const onValueChange = vi.fn();
    render(<Harness onValueChange={onValueChange} />);
    const internal = screen.getByRole("radio", { name: "内建接口" });
    const mcp = screen.getByRole("radio", { name: "官方 MCP" });

    internal.focus();
    expect(document.activeElement).toBe(internal);
    fireEvent.keyDown(internal, { key: "ArrowRight" });
    // Base UI 在 focus 后的下一个微任务把焦点移到新选项并提交选中
    await waitFor(() => expect(onValueChange).toHaveBeenCalledWith("mcp"));
    expect(screen.getByTestId("state").textContent).toBe("mcp");
    expect(document.activeElement).toBe(mcp);

    fireEvent.keyDown(mcp, { key: "ArrowLeft" });
    await waitFor(() => expect(screen.getByTestId("state").textContent).toBe("internal"));
    expect(document.activeElement).toBe(internal);

    // Tab 焦点管理：仅当前项是 tab 停靠点，其余 tabIndex=-1
    expect(internal.tabIndex).toBe(0);
    expect(mcp.tabIndex).toBe(-1);
  });

  it("disabled：组禁用时不响应点击/方向键，单选项禁用不选中", () => {
    const onValueChange = vi.fn();
    render(<Harness disabled onValueChange={onValueChange} />);
    fireEvent.click(screen.getByRole("radio", { name: "官方 MCP" }));
    fireEvent.keyDown(screen.getByRole("radio", { name: "内建接口" }), { key: "ArrowRight" });
    expect(onValueChange).not.toHaveBeenCalled();
    expect(screen.getByTestId("state").textContent).toBe("internal");
  });

  it("单选项 disabled 只禁用该项", () => {
    const onValueChange = vi.fn();
    render(
      <RadioGroup aria-label="单禁" value="a" onValueChange={onValueChange}>
        <RadioGroupItem value="a" label="可选" />
        <RadioGroupItem value="b" label="禁用" disabled />
      </RadioGroup>,
    );
    fireEvent.click(screen.getByRole("radio", { name: "禁用" }));
    expect(onValueChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("radio", { name: "可选" }));
    expect(onValueChange).not.toHaveBeenCalled(); // 已选中项再次点击不触发
  });

  it("非受控 defaultValue 也能切换（内部状态）", () => {
    render(
      <RadioGroup aria-label="非受控" defaultValue="a">
        <RadioGroupItem value="a" label="A" />
        <RadioGroupItem value="b" label="B" />
      </RadioGroup>,
    );
    expect(screen.getByRole("radio", { name: "A" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("radio", { name: "B" }));
    expect(screen.getByRole("radio", { name: "B" })).toHaveAttribute("aria-checked", "true");
  });
});
