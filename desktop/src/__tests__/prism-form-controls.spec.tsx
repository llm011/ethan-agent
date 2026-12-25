import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useRef, useState } from "react";
import { Input } from "@ethan/shared/ui/input";
import { Textarea } from "@ethan/shared/ui/textarea";

afterEach(cleanup);

describe("Prism Input 兼容层", () => {
  it("保留受控 value/onChange、ref、表单属性和 aria-invalid", () => {
    function Harness() {
      const ref = useRef<HTMLInputElement>(null);
      const [value, setValue] = useState("");
      return (
        <form data-testid="form">
          <Input
            ref={ref}
            name="title"
            form="main-form"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            aria-invalid={value.length > 10}
            placeholder="标题"
          />
        </form>
      );
    }
    render(<Harness />);
    const input = screen.getByPlaceholderText("标题") as HTMLInputElement;
    expect(input).toHaveAttribute("name", "title");
    expect(input).toHaveAttribute("form", "main-form");
    expect(input).toHaveAttribute("data-slot", "input");
    fireEvent.change(input, { target: { value: "abc" } });
    expect(input.value).toBe("abc");
    expect(input.getAttribute("aria-invalid")).toBe("false");
  });

  it("支持非受控 defaultValue 与 form.reset()", () => {
    function Harness() {
      const formRef = useRef<HTMLFormElement>(null);
      return (
        <form ref={formRef}>
          <Input name="title" defaultValue="初始值" />
          <button type="button" onClick={() => formRef.current?.reset()}>重置</button>
        </form>
      );
    }
    render(<Harness />);
    const input = screen.getByRole("textbox") as HTMLInputElement;
    expect(input.value).toBe("初始值");
    fireEvent.change(input, { target: { value: "改掉" } });
    fireEvent.click(screen.getByRole("button", { name: "重置" }));
    expect(input.value).toBe("初始值");
  });

  it("保留 IME composition 事件语义", () => {
    const onCompositionStart = vi.fn();
    const onCompositionEnd = vi.fn();
    const onChange = vi.fn();
    render(
      <Input
        value=""
        onChange={onChange}
        onCompositionStart={onCompositionStart}
        onCompositionEnd={onCompositionEnd}
      />,
    );
    const input = screen.getByRole("textbox");
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "你好" } });
    fireEvent.compositionEnd(input, { target: { value: "你好" } });
    expect(onCompositionStart).toHaveBeenCalledOnce();
    expect(onChange).toHaveBeenCalledOnce();
    expect(onCompositionEnd).toHaveBeenCalledOnce();
  });
});

describe("Prism Textarea 兼容层", () => {
  it("保留受控值、ref、placeholder、name 和原生表单事件", () => {
    const onChange = vi.fn();
    function Harness() {
      const ref = useRef<HTMLTextAreaElement>(null);
      const [value, setValue] = useState("");
      return (
        <form>
          <Textarea
            ref={ref}
            name="content"
            value={value}
            onChange={(e) => {
              onChange(e);
              setValue(e.target.value);
            }}
            placeholder="正文"
            aria-label="正文"
          />
        </form>
      );
    }
    render(<Harness />);
    const textarea = screen.getByLabelText("正文") as HTMLTextAreaElement;
    expect(textarea.tagName).toBe("TEXTAREA");
    expect(textarea).toHaveAttribute("data-slot", "textarea");
    expect(textarea).toHaveAttribute("name", "content");
    fireEvent.change(textarea, { target: { value: "第一行\n第二行" } });
    expect(textarea.value).toBe("第一行\n第二行");
    expect(onChange).toHaveBeenCalledOnce();
  });

  it("支持 defaultValue 与表单重置", () => {
    function Harness() {
      const formRef = useRef<HTMLFormElement>(null);
      return (
        <form ref={formRef}>
          <Textarea name="content" defaultValue="原文" aria-label="正文" />
          <button type="button" onClick={() => formRef.current?.reset()}>重置</button>
        </form>
      );
    }
    render(<Harness />);
    const textarea = screen.getByLabelText("正文") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "修改" } });
    fireEvent.click(screen.getByRole("button", { name: "重置" }));
    expect(textarea.value).toBe("原文");
  });
});
