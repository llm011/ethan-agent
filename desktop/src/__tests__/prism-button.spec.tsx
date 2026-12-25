import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Button } from "@ethan/shared/ui/button";

afterEach(cleanup);

describe("Prism Button 适配", () => {
  it("保留原生 button 行为与 Ethan variant/size 语义", () => {
    const onClick = vi.fn();
    render(
      <>
        <Button onClick={onClick}>保存</Button>
        <Button variant="outline" size="sm">取消</Button>
        <Button variant="ghost" size="icon" aria-label="更多" />
        <Button disabled>禁用</Button>
      </>,
    );

    const save = screen.getByRole("button", { name: "保存" });
    expect(save).toHaveAttribute("type", "button");
    expect(save).toHaveAttribute("data-variant", "primary");
    expect(save).toHaveAttribute("data-ethan-variant", "default");
    expect(save.className).toContain("h-8");
    fireEvent.click(save);
    expect(onClick).toHaveBeenCalledOnce();

    const cancel = screen.getByRole("button", { name: "取消" });
    expect(cancel).toHaveAttribute("data-variant", "secondary");
    expect(cancel.className).toContain("h-7");

    const icon = screen.getByRole("button", { name: "更多" });
    expect(icon).toHaveAttribute("data-ethan-variant", "ghost");
    expect(icon.className).toContain("size-8");

    expect(screen.getByRole("button", { name: "禁用" })).toBeDisabled();
  });

  it("保留 type=submit 与表单提交语义", () => {
    const onSubmit = vi.fn((event: React.FormEvent) => event.preventDefault());
    render(
      <form onSubmit={onSubmit}>
        <Button type="submit">提交</Button>
      </form>,
    );
    fireEvent.click(screen.getByRole("button", { name: "提交" }));
    expect(onSubmit).toHaveBeenCalledOnce();
  });
});
