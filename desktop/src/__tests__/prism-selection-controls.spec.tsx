import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { Checkbox, CheckboxIndicator } from "@ethan/shared/ui/checkbox";
import { Switch } from "@ethan/shared/ui/switch";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectScrollDownButton,
  SelectScrollUpButton,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@ethan/shared/ui/select";

afterEach(cleanup);

/** 模拟一次真实的鼠标点击序列（Base UI Select.Item 需要 pointerdown 落在 item 上才提交 click）。 */
function realClick(el: Element) {
  fireEvent.pointerDown(el, { pointerType: "mouse", button: 0 });
  fireEvent.mouseDown(el, { button: 0 });
  fireEvent.pointerUp(el, { pointerType: "mouse", button: 0 });
  fireEvent.mouseUp(el, { button: 0 });
  fireEvent.click(el, { detail: 1 });
}

describe("Prism Checkbox 兼容层", () => {
  it("受控 checked + onCheckedChange 切换、Indicator 渲染与 data-slot", () => {
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <>
          <Checkbox checked={checked} onCheckedChange={setChecked} aria-label="同意条款" className="custom-cb">
            <CheckboxIndicator data-testid="indicator">✓</CheckboxIndicator>
          </Checkbox>
          <span data-testid="state">{String(checked)}</span>
        </>
      );
    }
    render(<Harness />);
    const cb = screen.getByRole("checkbox", { name: "同意条款" });
    expect(cb).toHaveAttribute("data-slot", "checkbox");
    expect(cb).toHaveAttribute("aria-checked", "false");
    expect(cb.className).toContain("prism-checkbox-root");
    expect(cb.className).toContain("custom-cb");

    fireEvent.click(cb);
    expect(screen.getByTestId("state").textContent).toBe("true");
    expect(cb).toHaveAttribute("aria-checked", "true");
    expect(cb).toHaveAttribute("data-checked", "");

    fireEvent.click(cb);
    expect(screen.getByTestId("state").textContent).toBe("false");
  });

  it("disabled 时不触发 onCheckedChange", () => {
    const onCheckedChange = vi.fn();
    render(<Checkbox disabled onCheckedChange={onCheckedChange} aria-label="禁用框" />);
    fireEvent.click(screen.getByRole("checkbox"));
    expect(onCheckedChange).not.toHaveBeenCalled();
  });

  it("支持 <label htmlFor> 关联点击切换，且 label 文本成为可访问名称", () => {
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <>
          <label htmlFor="agree-cb">同意协议</label>
          <Checkbox id="agree-cb" checked={checked} onCheckedChange={setChecked} />
        </>
      );
    }
    render(<Harness />);
    const cb = screen.getByRole("checkbox", { name: "同意协议" });
    expect(cb).toHaveAttribute("id");
    fireEvent.click(screen.getByText("同意协议"));
    expect(cb).toHaveAttribute("aria-checked", "true");
  });

  it("原生表单提交（name/value）与 form.reset()、非受控 defaultChecked 保持语义", async () => {
    let submitted: string[][] = [];
    function Harness() {
      const formRef = useRef<HTMLFormElement>(null);
      return (
        <form
          ref={formRef}
          onSubmit={(e) => {
            e.preventDefault();
            submitted = Array.from(new FormData(e.currentTarget).entries()) as string[][];
          }}
        >
          <Checkbox name="tags" value="a" defaultChecked aria-label="标签A" />
          <Checkbox name="tags" value="b" aria-label="标签B" />
          <button type="submit">提交</button>
          <button type="button" onClick={() => formRef.current?.reset()}>重置</button>
        </form>
      );
    }
    render(<Harness />);
    const cbA = screen.getByRole("checkbox", { name: "标签A" });
    const cbB = screen.getByRole("checkbox", { name: "标签B" });

    fireEvent.click(cbB);
    fireEvent.click(screen.getByRole("button", { name: "提交" }));
    expect(submitted).toEqual([
      ["tags", "a"],
      ["tags", "b"],
    ]);

    // 取消 A 并重置：回到 defaultChecked 状态
    fireEvent.click(cbA);
    expect(cbA).toHaveAttribute("aria-checked", "false");
    fireEvent.click(screen.getByRole("button", { name: "重置" }));
    await waitFor(() => expect(cbA).toHaveAttribute("aria-checked", "true"));
    expect(cbB).toHaveAttribute("aria-checked", "false");
  });
});

describe("Prism Switch 兼容层", () => {
  it("连续多次受控切换不卡死：checked 回传与 aria-checked 同步（4 次点击）", () => {
    const onCheckedChange = vi.fn();
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <>
          <Switch
            id="feat-switch"
            checked={checked}
            onCheckedChange={(next) => {
              onCheckedChange(next);
              setChecked(next);
            }}
          />
          <span data-testid="sw-state">{checked ? "on" : "off"}</span>
        </>
      );
    }
    render(<Harness />);
    const sw = screen.getByRole("switch");
    expect(sw).toHaveAttribute("data-slot", "switch");
    expect(sw).toHaveAttribute("aria-checked", "false");

    for (const expected of [true, false, true, false]) {
      fireEvent.click(sw);
      expect(screen.getByTestId("sw-state").textContent).toBe(expected ? "on" : "off");
      expect(sw).toHaveAttribute("aria-checked", String(expected));
      expect(sw, `switch input.checked should be ${expected}`).toHaveProperty("checked", expected);
    }
    expect(onCheckedChange.mock.calls.map((c) => c[0])).toEqual([true, false, true, false]);
  });

  it("支持 label 文案包裹与外部 label htmlFor 点击切换，disabled 不触发", () => {
    function Harness() {
      const [a, setA] = useState(false);
      return (
        <>
          <Switch label="开启通知" checked={a} onCheckedChange={setA} />
          <label htmlFor="sw-external">外部开关</label>
          <Switch id="sw-external" disabled onCheckedChange={vi.fn()} />
        </>
      );
    }
    render(<Harness />);
    const innerLabelled = screen.getByRole("switch", { name: "开启通知" });
    fireEvent.click(screen.getByText("开启通知"));
    expect(innerLabelled).toHaveProperty("checked", true);

    const external = screen.getByRole("switch", { name: "外部开关" });
    expect(external).toBeDisabled();
    fireEvent.click(screen.getByText("外部开关"));
    expect(external).toHaveProperty("checked", false);
  });

  it("原生表单 name/value/form/required 与 form.reset() 语义", () => {
    let submitted: Record<string, string> = {};
    function Harness() {
      const formRef = useRef<HTMLFormElement>(null);
      const [checked, setChecked] = useState(true);
      return (
        <form
          id="sw-form"
          ref={formRef}
          onSubmit={(e) => {
            e.preventDefault();
            submitted = Object.fromEntries(new FormData(e.currentTarget).entries()) as Record<string, string>;
          }}
        >
          <Switch
            name="enabled"
            value="yes"
            form="sw-form"
            required
            defaultChecked={checked}
            checked={checked}
            onCheckedChange={setChecked}
            aria-label="表单开关"
          />
          <button type="submit">提交</button>
          <button type="button" onClick={() => formRef.current?.reset()}>重置</button>
        </form>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "提交" }));
    expect(submitted).toEqual({ enabled: "yes" });

    fireEvent.click(screen.getByRole("switch"));
    expect(screen.getByRole("switch")).toHaveProperty("checked", false);
    fireEvent.click(screen.getByRole("button", { name: "重置" }));
    expect(screen.getByRole("switch")).toHaveProperty("checked", true);
  });
});

describe("Prism Select 兼容层", () => {
  it("placeholder、展开渲染选项、鼠标点击改变 value 并回调", async () => {
    const onValueChange = vi.fn();
    function Harness() {
      const [value, setValue] = useState("");
      return (
        <>
          <Select
            value={value}
            onValueChange={(v: unknown) => {
              onValueChange(v);
              setValue(String(v));
            }}
          >
            <SelectTrigger className="w-[160px]" aria-label="水果选择">
              <SelectValue placeholder="请选择水果" />
            </SelectTrigger>
            <SelectContent className="custom-popup">
              <SelectItem value="apple">苹果</SelectItem>
              <SelectItem value="banana">香蕉</SelectItem>
            </SelectContent>
          </Select>
          <span data-testid="selected">{value || "empty"}</span>
        </>
      );
    }
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "水果选择" });
    expect(trigger).toHaveAttribute("data-slot", "select-trigger");
    expect(trigger).toHaveAttribute("data-size", "default");
    expect(trigger.textContent).toContain("请选择水果");

    realClick(trigger);
    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));

    const popup = document.querySelector("[data-slot='select-content']") as HTMLElement;
    expect(popup).toBeTruthy();
    expect(popup.className).toContain("custom-popup");
    expect(popup.className).toContain("prism-select-popup");

    const items = screen.getAllByRole("option");
    expect(items[0]).toHaveAttribute("data-slot", "select-item");
    realClick(items[1]);

    await waitFor(() => expect(screen.getByTestId("selected").textContent).toBe("banana"));
    expect(onValueChange).toHaveBeenCalledWith("banana");
    await waitFor(() => expect(screen.getByRole("combobox").getAttribute("aria-expanded")).toBe("false"));
  });

  it("保留 SelectValue 函数 children 自定义渲染与 SelectTrigger size=sm", async () => {
    render(
      <Select value="pro" items={[{ value: "pro", label: "专业版" }]} onValueChange={() => {}}>
        <SelectTrigger size="sm" aria-label="套餐">
          <SelectValue>
            {(v: string) => <span data-testid="custom-val">当前：{v}</span>}
          </SelectValue>
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="pro">专业版</SelectItem>
        </SelectContent>
      </Select>,
    );
    const trigger = screen.getByRole("combobox", { name: "套餐" });
    expect(trigger).toHaveAttribute("data-size", "sm");
    expect(screen.getByTestId("custom-val").textContent).toBe("当前：pro");
  });

  it("SelectGroup / SelectLabel / SelectSeparator 组合可访问且不报错", async () => {
    render(
      <Select defaultValue="a" onValueChange={() => {}}>
        <SelectTrigger aria-label="分组下拉">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectGroup data-testid="group-a">
            <SelectLabel>分组一</SelectLabel>
            <SelectItem value="a">选项 A</SelectItem>
            <SelectSeparator data-testid="sep" />
            <SelectItem value="b">选项 B</SelectItem>
          </SelectGroup>
        </SelectContent>
      </Select>,
    );
    realClick(screen.getByRole("combobox"));
    await waitFor(() => expect(screen.getByText("分组一")).toBeTruthy());

    const group = screen.getByRole("group", { name: "分组一" });
    expect(group).toHaveAttribute("data-slot", "select-group");
    expect(screen.getByTestId("sep")).toHaveAttribute("role", "separator");
  });

  it("disabled 的 Select 不展开；禁用选项点击不触发 onValueChange", async () => {
    const onValueChange = vi.fn();
    render(
      <>
        <Select value="a" disabled onValueChange={onValueChange}>
          <SelectTrigger aria-label="禁用下拉">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="a">A</SelectItem>
          </SelectContent>
        </Select>
        <Select defaultValue="a" onValueChange={onValueChange}>
          <SelectTrigger aria-label="含禁用项下拉">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="a">A</SelectItem>
            <SelectItem value="b" disabled>B 禁用</SelectItem>
          </SelectContent>
        </Select>
      </>,
    );

    const disabledTrigger = screen.getByRole("combobox", { name: "禁用下拉" });
    expect(disabledTrigger).toBeDisabled();
    realClick(disabledTrigger);
    expect(disabledTrigger).toHaveAttribute("aria-expanded", "false");

    const normalTrigger = screen.getByRole("combobox", { name: "含禁用项下拉" });
    realClick(normalTrigger);
    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
    const disabledOpt = screen.getAllByRole("option")[1];
    realClick(disabledOpt);
    expect(onValueChange).not.toHaveBeenCalledWith("b");
  });

  it("键盘 ArrowDown 展开与 Escape 关闭、再次打开正常", async () => {
    render(
      <Select defaultValue="a" onValueChange={() => {}}>
        <SelectTrigger aria-label="键盘下拉">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="a">Alpha</SelectItem>
          <SelectItem value="b">Beta</SelectItem>
        </SelectContent>
      </Select>,
    );
    const trigger = screen.getByRole("combobox");
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));

    fireEvent.keyDown(document.activeElement || trigger, { key: "Escape" });
    await waitFor(() => expect(screen.getByRole("combobox").getAttribute("aria-expanded")).toBe("false"));

    // 再次通过鼠标点击打开
    realClick(screen.getByRole("combobox"));
    await waitFor(() => expect(screen.getByRole("combobox").getAttribute("aria-expanded")).toBe("true"));
  });

  it("保留 SelectScrollUpButton / SelectScrollDownButton 导出可用", () => {
    render(
      <>
        <SelectScrollUpButton data-testid="up" />
        <SelectScrollDownButton data-testid="down" />
      </>,
    );
    expect(screen.getByTestId("up")).toHaveAttribute("data-slot", "select-scroll-up-button");
    expect(screen.getByTestId("down")).toHaveAttribute("data-slot", "select-scroll-down-button");
  });
});

describe("嵌套 label 与包裹契约补充回归", () => {
  it("Checkbox 被外层 <label> 直接包裹时点击文本仍切换", () => {
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <label>
          <Checkbox checked={checked} onCheckedChange={setChecked} />
          外层包裹勾选
        </label>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByText("外层包裹勾选"));
    expect(screen.getByRole("checkbox")).toHaveAttribute("aria-checked", "true");
  });

  it("Switch 不传 label 时不渲染嵌套 label，可被外层 <label> 包裹或外部 label htmlFor 关联", () => {
    function Harness() {
      const [a, setA] = useState(false);
      const [b, setB] = useState(false);
      return (
        <>
          <label>
            <Switch checked={a} onCheckedChange={setA} />
            内包开关
          </label>
          <label htmlFor="sw-outer-assoc">外部关联开关</label>
          <Switch id="sw-outer-assoc" checked={b} onCheckedChange={setB} />
        </>
      );
    }
    const { container } = render(<Harness />);
    expect(container.querySelectorAll("label label")).toHaveLength(0);

    const switches = screen.getAllByRole("switch");
    fireEvent.click(switches[0]);
    expect(switches[0]).toHaveProperty("checked", true);

    fireEvent.click(screen.getByText("外部关联开关"));
    expect(switches[1]).toHaveProperty("checked", true);
  });
});

describe("Checkbox 半选（indeterminate）与调用方迁移回归", () => {
  it("indeterminate：aria-checked=mixed、data-indeterminate，点击回调回传新值", () => {
    const seen: boolean[] = [];
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <>
          <Checkbox
            aria-label="全选当前筛选"
            checked={checked}
            indeterminate
            onCheckedChange={(next) => {
              seen.push(next);
              setChecked(next);
            }}
          />
          <span data-testid="mixed-state">{String(checked)}</span>
        </>
      );
    }
    render(<Harness />);
    const cb = screen.getByRole("checkbox", { name: "全选当前筛选" });
    expect(cb).toHaveAttribute("aria-checked", "mixed");
    expect(cb).toHaveAttribute("data-indeterminate", "");
    fireEvent.click(cb);
    expect(seen).toEqual([true]);
    expect(screen.getByTestId("mixed-state").textContent).toBe("true");
    fireEvent.click(cb);
    expect(seen).toEqual([true, false]);
    expect(screen.getByTestId("mixed-state").textContent).toBe("false");
  });

  it("外层 <label> 包裹时点击文字也能切换，且不产生重复 text 命中", () => {
    function Harness() {
      const [checked, setChecked] = useState(false);
      return (
        <label className="flex items-center gap-1.5">
          <Checkbox checked={checked} onCheckedChange={setChecked} />
          只分享卡片
        </label>
      );
    }
    render(<Harness />);
    const cb = screen.getByRole("checkbox", { name: "只分享卡片" });
    fireEvent.click(screen.getByText("只分享卡片"));
    expect(cb).toHaveAttribute("aria-checked", "true");
    fireEvent.click(cb);
    expect(cb).toHaveAttribute("aria-checked", "false");
  });

  it("点击链接/按钮不触发 checkbox，onClick stopPropagation 保持（卡片勾选）", () => {
    const onCheckedChange = vi.fn();
    render(
      <div>
        <Checkbox aria-label="选择对话" checked={false} onCheckedChange={onCheckedChange} />
        <button type="button">编辑</button>
      </div>,
    );
    fireEvent.click(screen.getByRole("button", { name: "编辑" }));
    expect(onCheckedChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox", { name: "选择对话" }));
    expect(onCheckedChange).toHaveBeenCalledWith(true);
  });
});
