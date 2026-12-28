import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Spinner } from "@ethan/shared/ui/spinner";

afterEach(cleanup);

describe("Prism Spinner 兼容层", () => {
  it("保留 status role、可访问名称、尺寸和 className", () => {
    render(<Spinner size="sm" label="预览中" aria-hidden className="h-3.5 w-3.5 text-current" />);
    const spinner = document.querySelector("[data-slot='spinner']") as HTMLElement;
    expect(spinner).toHaveAttribute("data-size", "sm");
    expect(spinner).toHaveAttribute("data-slot", "spinner");
    expect(spinner.className).toContain("prism-spinner");
    expect(spinner.className).toContain("h-3.5");
    expect(spinner.className).toContain("text-current");
    expect(spinner).toHaveAttribute("aria-hidden", "true");
  });

  it("使用默认加载名称和中等尺寸", () => {
    render(<Spinner />);
    const spinner = screen.getByRole("status", { name: "加载中" });
    expect(spinner).toHaveAttribute("data-size", "md");
  });
});
