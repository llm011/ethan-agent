import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { filterPausedSchedules, filterScheduleTags, scheduleTagBackground } from "@ethan/shared/lib/schedule-tags";
import { ScheduleTagChips, ScheduleTagsInput } from "@ethan/shared/components/schedule-tags";
import { Toaster } from "@ethan/shared/components/toaster";
import { ScheduleCreateDialog } from "@ethan/shared/components/schedule-create-dialog";

afterEach(cleanup);

describe("schedule tags", () => {
  it("uses stable custom-label color, overriding two built-in scene colors", () => {
    expect(scheduleTagBackground([], "work")).not.toBe(scheduleTagBackground([], "life"));
    expect(scheduleTagBackground(["z", "a"], "work")).toBe(scheduleTagBackground(["a", "z"], "life"));
    expect(scheduleTagBackground(["生活", "a"], "life")).toBe(scheduleTagBackground(["a"], "work"));
    expect(scheduleTagBackground(["a"])).toContain("/10 dark:bg-");
    expect(scheduleTagBackground(["a"])).toContain("/15");
  });
  it("hides paused by default and supports OR tag selection without scene leakage", () => {
    const jobs = [{ scene: "work", tags: ["a"], status: "active" }, { scene: "life", tags: ["b"], status: "paused" }, { scene: "life", tags: [], status: "active" }];
    expect(filterPausedSchedules(jobs, false)).toEqual([jobs[0], jobs[2]]);
    expect(filterPausedSchedules(jobs, true)).toBe(jobs);
    expect(filterScheduleTags(jobs, ["scene:work", "tag:b"])).toEqual([jobs[0], jobs[1]]);
    expect(filterScheduleTags(jobs, [])).toBe(jobs);
    expect(filterScheduleTags(jobs, ["tag:work"])).toEqual([]);
  });
  it("shows every chip and trims/deduplicates editor additions", () => {
    render(<ScheduleTagChips tags={["a", "b", "a"]} />);
    expect(screen.getAllByText("a")).toHaveLength(1);
    expect(screen.getByText("b")).toBeTruthy();
    // 每个 chip 都有背景色
    expect(screen.getByText("a").className).toMatch(/bg-\w+-500\/10/);
    expect(screen.getByText("b").className).toMatch(/bg-\w+-500\/10/);
    cleanup();
    const change = vi.fn();
    render(<ScheduleTagsInput tags={["a"]} onChange={change} />);
    // 平时只显示既有标签和「+」，输入框不占位
    expect(screen.queryByLabelText("新增任务标签")).toBeNull();
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: " b " } });
    fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Enter" });
    expect(change).toHaveBeenCalledWith(["a", "b"]);
    // 提交后退出编辑态
    expect(screen.queryByLabelText("新增任务标签")).toBeNull();
    fireEvent.click(screen.getByLabelText("移除标签 a"));
    expect(change).toHaveBeenCalledWith([]);
  });
  it("supports check/cancel buttons, escape, and toast on duplicate names", async () => {
    const change = vi.fn();
    render(<><ScheduleTagsInput tags={["a"]} onChange={change} leadingTags={["工作"]} /><Toaster /></>);
    // 「工作」是内置标签，重名提示且不提交
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "工作" } });
    fireEvent.click(screen.getByLabelText("确认添加标签"));
    expect(change).not.toHaveBeenCalled();
    expect(await screen.findByText(/已存在/)).toBeTruthy();
    cleanup();
    render(<ScheduleTagsInput tags={["a"]} onChange={change} />);
    // 取消按钮直接收起
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "x" } });
    fireEvent.click(screen.getByLabelText("取消添加标签"));
    expect(screen.queryByLabelText("新增任务标签")).toBeNull();
    // 打勾提交
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: " b " } });
    fireEvent.click(screen.getByLabelText("确认添加标签"));
    expect(change).toHaveBeenLastCalledWith(["a", "b"]);
    // Escape 取消
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Escape" });
    expect(screen.queryByLabelText("新增任务标签")).toBeNull();
  });
  it("renders scene as clickable chips instead of separate category buttons", () => {
    const change = vi.fn();
    const onSceneChange = vi.fn();
    render(<ScheduleTagsInput tags={["a"]} onChange={change} scene="work" onSceneChange={onSceneChange} />);
    const work = screen.getByRole("button", { name: "工作" });
    const life = screen.getByRole("button", { name: "生活" });
    expect(work).toHaveAttribute("aria-pressed", "true");
    expect(life).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(life);
    expect(onSceneChange).toHaveBeenCalledWith("life");
    // 场景标签保留但不可添加同名自定义标签
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "生活" } });
    fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Enter" });
    expect(change).not.toHaveBeenCalled();
  });
  it("creates tasks with all tags and handles backend errors", async () => {
    const create = vi.fn().mockRejectedValue(new Error("invalid cron"));
    render(<ScheduleCreateDialog open scene="life" onCancel={vi.fn()} onCreate={create} />);
    fireEvent.change(screen.getByLabelText("任务名称"), { target: { value: "task" } });
    fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "prompt" } });
    fireEvent.click(screen.getByLabelText("添加标签"));
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "custom" } });
    fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Enter" });
    fireEvent.click(screen.getByText("创建"));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ tags: ["custom"], scene: "life", session_id: "" })));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid cron");
  });
});


it("keeps custom scene in create rather than silently reverting to work", async () => {
  const create = vi.fn().mockResolvedValue(undefined);
  render(<ScheduleCreateDialog open scene="study" onCancel={vi.fn()} onCreate={create} />);
  expect(screen.getByRole("button", { name: "study" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("任务名称"), { target: { value: "task" } });
  fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "prompt" } });
  fireEvent.click(screen.getByText("创建"));
  await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ scene: "study" })));
});
