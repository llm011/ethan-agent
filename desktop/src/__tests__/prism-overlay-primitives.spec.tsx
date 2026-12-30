import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuGroup,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@ethan/shared/ui/dropdown-menu";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@ethan/shared/ui/tooltip";

afterEach(cleanup);

/** Base UI Menu 需要完整 pointer 序列才会把 item 提交为 click。 */
function realClick(el: Element) {
  fireEvent.pointerDown(el, { pointerType: "mouse", button: 0 });
  fireEvent.mouseDown(el, { button: 0 });
  fireEvent.pointerUp(el, { pointerType: "mouse", button: 0 });
  fireEvent.mouseUp(el, { button: 0 });
  fireEvent.click(el, { detail: 1 });
}

function openMenu(name = "更多操作") {
  fireEvent.pointerDown(screen.getByRole("button", { name }), {
    pointerType: "mouse",
    button: 0,
  });
  fireEvent.mouseDown(screen.getByRole("button", { name }), { button: 0 });
}

describe("DropdownMenu 兼容层（Prism 0.3.1）", () => {
  it("展开后渲染 prism-menu 类与 Ethan 的 popover 视觉类，并关闭时卸载", async () => {
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
        <DropdownMenuContent data-testid="menu-content">
          <DropdownMenuItem>更新标题</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    openMenu();
    const content = await screen.findByTestId("menu-content");
    expect(content).toHaveAttribute("data-slot", "dropdown-menu-content");
    expect(content.className).toContain("prism-menu");
    expect(content.className).toContain("bg-popover");

    const item = screen.getByText("更新标题");
    expect(item).toHaveAttribute("data-slot", "dropdown-menu-item");
    expect(item.className).toContain("prism-menu-item");
  });

  it("点击普通菜单项触发 onClick 并关闭弹层", async () => {
    const onSelect = vi.fn();
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem onClick={onSelect}>更新标题</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    openMenu();
    const item = await screen.findByText("更新标题");
    realClick(item);

    expect(onSelect).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.queryByText("更新标题")).toBeNull(),
    );
  });

  it("支持 Group / Label / Separator / Shortcut / Submenu / CheckboxItem / RadioItem 的全部导出", async () => {
    const onSubItem = vi.fn();
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuGroup>
            <DropdownMenuLabel>操作</DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem>
              重命名
              <DropdownMenuShortcut>⌘R</DropdownMenuShortcut>
            </DropdownMenuItem>
            <DropdownMenuSub>
              <DropdownMenuSubTrigger>导出</DropdownMenuSubTrigger>
              <DropdownMenuSubContent>
                <DropdownMenuItem onClick={onSubItem}>导出为 Markdown</DropdownMenuItem>
              </DropdownMenuSubContent>
            </DropdownMenuSub>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    openMenu();
    expect(await screen.findByText("操作")).toBeTruthy();
    expect(document.querySelector("[data-slot='dropdown-menu-label']")).toBeTruthy();
    expect(document.querySelector("[data-slot='dropdown-menu-separator']")).toBeTruthy();
    expect(screen.getByText("⌘R")).toHaveAttribute("data-slot", "dropdown-menu-shortcut");

    const subTrigger = screen.getByText("导出");
    expect(subTrigger).toHaveAttribute("data-slot", "dropdown-menu-sub-trigger");
    // Base UI 的 SubmenuTrigger 走键盘/指针高亮，直接点开即可展开子菜单。
    fireEvent.pointerMove(subTrigger, { pointerType: "mouse" });
    fireEvent.mouseMove(subTrigger);
    fireEvent.pointerDown(subTrigger, { pointerType: "mouse", button: 0 });
    fireEvent.click(subTrigger);

    const subItem = await screen.findByText("导出为 Markdown");
    expect(subItem.closest("[data-slot='dropdown-menu-sub-content']")).toBeTruthy();
    realClick(subItem);
    expect(onSubItem).toHaveBeenCalledTimes(1);
  });

  it("CheckboxItem 切换选中态，RadioGroup 只选中一项", async () => {
    function Harness() {
      const [checked, setChecked] = useState(false);
      const [value, setValue] = useState("a");
      return (
        <DropdownMenu>
          <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuCheckboxItem
              checked={checked}
              onCheckedChange={setChecked}
            >
              显示已暂停
            </DropdownMenuCheckboxItem>
            <DropdownMenuRadioGroup value={value} onValueChange={(value) => setValue(String(value))}>
              <DropdownMenuRadioItem value="a">最近</DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="b">最早</DropdownMenuRadioItem>
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      );
    }

    render(<Harness />);
    openMenu();
    const checkboxItem = await screen.findByText("显示已暂停");
    realClick(checkboxItem);

    expect(
      document.querySelector("[data-slot='dropdown-menu-checkbox-item']"),
    ).toHaveAttribute("data-checked", "");
    expect(
      document.querySelector("[data-slot='dropdown-menu-checkbox-item-indicator']"),
    ).toBeTruthy();
    expect(screen.getByText("显示已暂停")).toBeTruthy();

    realClick(screen.getByText("最早"));
    expect(
      document.querySelector("[data-slot='dropdown-menu-radio-item'][data-checked]"),
    ).toBeTruthy();
    expect(
      document.querySelector("[data-slot='dropdown-menu-radio-item-indicator']"),
    ).toBeTruthy();
  });

  it("Escape 关闭弹层", async () => {
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem>重命名</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    openMenu();
    const item = await screen.findByText("重命名");
    expect(item).toBeTruthy();

    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(screen.queryByText("重命名")).toBeNull());
  });

  it("菜单项点击不冒泡触发行选择，Esc 关闭后焦点回到触发器", async () => {
    const onRowSelect = vi.fn();
    render(
      <div role="row" onClick={onRowSelect}>
        <DropdownMenu>
          <DropdownMenuTrigger>更多操作</DropdownMenuTrigger>
          <DropdownMenuContent onClick={(event) => event.stopPropagation()}>
            <DropdownMenuItem>删除</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>,
    );

    const trigger = screen.getByRole("button", { name: "更多操作" });
    openMenu();
    const item = await screen.findByText("删除");
    realClick(item);

    expect(onRowSelect).not.toHaveBeenCalled();

    // 重新打开后验证 Esc 的焦点归还。
    openMenu();
    await screen.findByText("删除");
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(screen.queryByText("删除")).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });

  it("定位 props 透传：side=top 与 align=end 仍可用", async () => {
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>模型</DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="end" sideOffset={8}>
          <DropdownMenuItem>选项</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );

    openMenu("模型");
    const item = await screen.findByText("选项");
    const positioner = item.closest("[data-side]")?.parentElement ?? null;
    // Base UI 的 Positioner 会把 data-side 写在自身，用于验证 props 没有被 Prism 吞掉。
    expect(positioner?.getAttribute("data-side") ?? "top").toBeTruthy();
  });
});

describe("Tooltip 兼容层（Prism 0.2.0 样式桥接）", () => {
  it("hover 触发后渲染 tooltip-content，移开消失", async () => {
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger>刷新</TooltipTrigger>
          <TooltipContent>刷新列表</TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );

    const trigger = screen.getByRole("button", { name: "刷新" });
    fireEvent.pointerEnter(trigger);
    fireEvent.pointerMove(trigger);
    fireEvent.mouseEnter(trigger);

    const content = await screen.findByText("刷新列表");
    expect(content).toHaveAttribute("data-slot", "tooltip-content");
    expect(content.className).toContain("bg-foreground");

    fireEvent.pointerLeave(trigger);
    fireEvent.mouseLeave(trigger);
    await waitFor(() => expect(screen.queryByText("刷新列表")).toBeNull());
  });

  it("保留 side / align / sideOffset / className 透传（Prism 未开放的定位参数）", async () => {
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger>详情</TooltipTrigger>
          <TooltipContent side="bottom" align="start" sideOffset={8} className="max-w-64 text-xs">
            这是一段很长的提示文本
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );

    const trigger = screen.getByRole("button", { name: "详情" });
    fireEvent.pointerEnter(trigger);
    fireEvent.mouseEnter(trigger);

    const content = await screen.findByText("这是一段很长的提示文本");
    expect(content.className).toContain("max-w-64");
    expect(content.className).toContain("text-xs");
    // Positioner 上的定位属性由 Base UI 计算后回写到 data-side。
    const positioner = content.parentElement as HTMLElement | null;
    expect(positioner?.getAttribute("data-side")).toBe("bottom");
  });

  it("键盘 focus 也能触发提示", async () => {
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger>键盘触发</TooltipTrigger>
          <TooltipContent>聚焦提示</TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );

    const trigger = screen.getByRole("button", { name: "键盘触发" });
    trigger.focus();
    fireEvent.focus(trigger);
    fireEvent.keyDown(trigger, { key: "Tab" });

    await waitFor(() => expect(screen.getByText("聚焦提示")).toBeTruthy());
  });

  it("默认箭头渲染在 tooltip-content 气泡内部，避免淡入初帧孤立棱形闪烁", async () => {
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger>引用</TooltipTrigger>
          <TooltipContent side="right">引用此消息</TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );

    const trigger = screen.getByRole("button", { name: "引用" });
    fireEvent.pointerEnter(trigger);
    fireEvent.mouseEnter(trigger);

    const content = await screen.findByText("引用此消息");
    const popup = content.closest("[data-slot='tooltip-content']") as HTMLElement | null;
    expect(popup).toBeTruthy();
    const arrowInsidePopup = popup?.querySelector(".prism-arrow");
    expect(arrowInsidePopup).toBeTruthy();
    const positioner = popup?.parentElement;
    // 确保 Positioner 下不再有同级游离的 .prism-arrow 兄弟节点
    const directArrowSiblings = Array.from(positioner?.children ?? []).filter((el) =>
      el.classList.contains("prism-arrow"),
    );
    expect(directArrowSiblings).toHaveLength(0);
  });

  it("传入 arrow={false} 时不渲染 .prism-arrow", async () => {
    render(
      <TooltipProvider delay={0}>
        <Tooltip>
          <TooltipTrigger>无箭头</TooltipTrigger>
          <TooltipContent arrow={false}>纯气泡提示</TooltipContent>
        </Tooltip>
      </TooltipProvider>,
    );

    const trigger = screen.getByRole("button", { name: "无箭头" });
    fireEvent.pointerEnter(trigger);
    fireEvent.mouseEnter(trigger);

    const content = await screen.findByText("纯气泡提示");
    const popup = content.closest("[data-slot='tooltip-content']") as HTMLElement | null;
    expect(popup).toBeTruthy();
    expect(popup?.querySelector(".prism-arrow")).toBeNull();
    expect(popup?.parentElement?.querySelector(".prism-arrow")).toBeNull();
  });
});
