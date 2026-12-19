import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AgendaTagPicker, AgendaFields, AgendaChannels } from "@ethan/shared/components/agenda-fields";
import { EventDialog } from "./agenda-event-dialog";
import { AgendaBatchDialog } from "./agenda-batch-dialog";
import { AgendaTagDialog } from "./agenda-tag-dialog";

vi.mock("@/lib/api-misc", () => ({
  addAgendaBatchTags: vi.fn(), renameAgendaTag: vi.fn(), deleteAgendaTag: vi.fn(),
}));

afterEach(cleanup);
const props = { tags: ["工作", "个人"], channels: ["desktop"] as ("desktop" | "lark")[], onSettings: vi.fn() };

describe("Agenda fields", () => {
  it("creates tags preserving primary order and exposes explicit reorder", () => {
    const change = vi.fn();
    const { rerender } = render(<AgendaTagPicker value={["工作", "个人"]} tags={[]} onChange={change} />);
    fireEvent.click(screen.getByRole("button", { name: "前移 个人" }));
    expect(change).toHaveBeenLastCalledWith(["个人", "工作"]);
    rerender(<AgendaTagPicker value={["个人", "工作"]} tags={[]} onChange={change} />);
    fireEvent.change(screen.getByLabelText("新标签"), { target: { value: " 项目 " } });
    fireEvent.click(screen.getByRole("button", { name: "加入" }));
    expect(change).toHaveBeenLastCalledWith(["个人", "工作", "项目"]);
  });
  it("clears weekly days when switching to a one-off event", () => {
    const change = vi.fn();
    render(<AgendaFields value={{ title: "会议", when: "2030-01-01 09:00", repeat: "weekly", weekdays: [1] }} onChange={change} {...props} />);
    const trigger = screen.getByRole("combobox", { name: "重复" });
    expect(trigger.textContent).toContain("每周");
    fireEvent.click(trigger);
    const option = screen.getByRole("option", { name: "单次" });
    fireEvent.pointerDown(option);
    fireEvent.pointerUp(option);
    fireEvent.click(option);
    expect(change).toHaveBeenCalledWith(expect.objectContaining({ repeat: "none", weekdays: [] }));
  });
  it("shows availability and retains an unavailable explicitly selected channel", () => {
    const change = vi.fn();
    render(<AgendaChannels value={["lark"]} onChange={change} availability={{ lark: { available: false, reason: "尚未配置飞书接收人" } }} onSettings={props.onSettings} />);
    expect(screen.getByText("尚未配置飞书接收人")).toBeTruthy();
    expect((screen.getByRole("checkbox", { name: /飞书/ }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: /Desktop/ }));
    expect(change).toHaveBeenCalledWith(["lark", "desktop"]);
    fireEvent.click(screen.getByRole("button", { name: "打开通知渠道设置" }));
    expect(props.onSettings).toHaveBeenCalled();
  });
});

describe("Agenda dialogs", () => {
  it("manages prototype-shaped tag names without reading object prototype properties", () => {
    render(<AgendaTagDialog mode="manage" tags={["constructor", "toString", "__proto__"]} ids={[]} onCancel={vi.fn()} onUpdated={vi.fn()} />);
    for (const tag of ["constructor", "toString", "__proto__"]) {
      expect((screen.getByLabelText(`改名 ${tag}`) as HTMLInputElement).value).toBe(tag);
    }
    fireEvent.change(screen.getByLabelText("改名 __proto__"), { target: { value: "项目" } });
    expect((screen.getByLabelText("改名 __proto__") as HTMLInputElement).value).toBe("项目");
  });
  it("rejects an explicitly empty channel column before batch preview or submission", () => {
    const confirm = vi.fn();
    render(<AgendaBatchDialog open onConfirm={confirm} onCancel={vi.fn()} {...props} />);
    fireEvent.change(screen.getByLabelText("批量导入文本"), { target: { value: "2030-01-01 09:00|会议|||" } });
    fireEvent.click(screen.getByRole("button", { name: "生成预览" }));
    expect(screen.getByRole("alert").textContent).toContain("notification_channels");
    expect(screen.queryByLabelText("日程标题")).toBeNull();
    expect(confirm).not.toHaveBeenCalled();
  });
  it("blocks duplicate batch submits while the first request is pending", async () => {
    let resolve!: () => void;
    const confirm = vi.fn(() => new Promise<void>(done => { resolve = done; }));
    const cancel = vi.fn();
    render(<AgendaBatchDialog open onConfirm={confirm} onCancel={cancel} {...props} />);
    fireEvent.change(screen.getByLabelText("批量导入文本"), { target: { value: "2030-01-01 09:00|会议|||desktop" } });
    fireEvent.click(screen.getByRole("button", { name: "生成预览" }));
    const submit = screen.getByRole("button", { name: "一次添加 1 条" });
    fireEvent.click(submit);
    fireEvent.click(submit);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "提交中…" }) as HTMLButtonElement).disabled).toBe(true);
    resolve();
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
  });
  it("keeps a failed single create draft open and permits retry", async () => {
    const confirm = vi.fn().mockRejectedValueOnce(new Error("保存失败" )).mockResolvedValueOnce(undefined);
    const cancel = vi.fn();
    render(<EventDialog open editing={null} onConfirm={confirm} onCancel={cancel} {...props} />);
    fireEvent.change(screen.getByLabelText("日程标题"), { target: { value: "待保存" } });
    fireEvent.click(screen.getByRole("button", { name: /^添加$/ }));
    await screen.findByRole("alert");
    expect((screen.getByLabelText("日程标题") as HTMLInputElement).value).toBe("待保存");
    expect(cancel).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^添加$/ }));
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
    expect(confirm.mock.calls[1][0]).toMatchObject({ title: "待保存", tags: [], notification_channels: ["desktop"] });
  });
  it("edits a preview then submits the entire batch once, retaining it on failure", async () => {
    const confirm = vi.fn().mockRejectedValue(new Error("批量失败"));
    const cancel = vi.fn();
    render(<AgendaBatchDialog open onConfirm={confirm} onCancel={cancel} {...props} />);
    fireEvent.change(screen.getByLabelText("批量导入文本"), { target: { value: "2030-01-01 09:00|会议|说明|工作,个人|desktop,lark\n2030-01-02 10:00|复盘||" } });
    fireEvent.click(screen.getByRole("button", { name: "生成预览" }));
    fireEvent.change(screen.getAllByLabelText("日程标题")[0], { target: { value: "修改后的会议" } });
    fireEvent.click(screen.getByRole("button", { name: "一次添加 2 条" }));
    await screen.findByRole("alert");
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0][0]).toMatchObject([{ title: "修改后的会议", tags: ["工作", "个人"], notification_channels: ["desktop", "lark"] }, { title: "复盘", tags: [], notification_channels: ["desktop"] }]);
    expect(screen.getAllByLabelText("日程标题")).toHaveLength(2);
    expect(cancel).not.toHaveBeenCalled();
  });
});
