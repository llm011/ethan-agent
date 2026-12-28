import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Progress } from "@ethan/shared/ui/progress";

afterEach(cleanup);

describe("Prism Progress 兼容层", () => {
  it("暴露 progressbar ARIA 与归一化数值", () => {
    render(<Progress value={3} max={10} aria-label="导入进度" />);
    const bar = screen.getByRole("progressbar", { name: "导入进度" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "10");
    expect(bar).toHaveAttribute("aria-valuenow", "3");
    expect(bar).toHaveAttribute("aria-valuetext", "30%");
    expect(bar.querySelector("[data-slot='progress-track']")).not.toBeNull();
    expect(bar.querySelector("[data-slot='progress-indicator']")).not.toBeNull();
  });

  it("支持百分比和 null 不确定态", () => {
    const { rerender } = render(<Progress value={75} />);
    let bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "75");
    expect(bar).toHaveAttribute("aria-valuetext", "75%");

    rerender(<Progress value={null} aria-label="等待" />);
    bar = screen.getByRole("progressbar", { name: "等待" });
    expect(bar).not.toHaveAttribute("aria-valuenow");
  });
});

describe("Progress 边界归一化", () => {
  it("单值范围 0/0 不产生 NaN，并按完成态展示", () => {
    render(<Progress value={0} min={0} max={0} aria-label="零总量" />);
    const bar = screen.getByRole("progressbar", { name: "零总量" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "0");
    expect(bar).toHaveAttribute("aria-valuenow", "0");
    expect(bar).toHaveAttribute("aria-valuetext", "100%");
    expect(bar.getAttribute("aria-valuetext") ?? "").not.toContain("NaN");
  });

  it("反转范围回退到合法 0–100 区间并归一化值", () => {
    render(<Progress value={5} min={10} max={0} aria-label="异常范围" />);
    const bar = screen.getByRole("progressbar", { name: "异常范围" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "100");
    expect(bar).toHaveAttribute("aria-valuenow", "5");
    expect(bar).toHaveAttribute("aria-valuetext", "5%");
  });

  it("超界与非有限值保持 ARIA 一致", () => {
    const { rerender } = render(<Progress value={120} />);
    let bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "100");
    expect(bar).toHaveAttribute("aria-valuetext", "100%");

    rerender(<Progress value={-20} />);
    bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "0");
    expect(bar).toHaveAttribute("aria-valuetext", "0%");

    rerender(<Progress value={Number.NaN} aria-label="非有限" />);
    bar = screen.getByRole("progressbar", { name: "非有限" });
    expect(bar).not.toHaveAttribute("aria-valuenow");
    expect(bar.getAttribute("aria-valuetext") ?? "").not.toContain("NaN");
  });
});
