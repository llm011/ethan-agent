import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { filterPausedSchedules, filterScheduleTags, scheduleTagBackground } from "@ethan/shared/lib/schedule-tags";
import { ScheduleTagChips, ScheduleTagsInput } from "@ethan/shared/components/schedule-tags";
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
    cleanup();
    const change = vi.fn();
    render(<ScheduleTagsInput tags={["a"]} onChange={change} />);
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: " b " } });
    fireEvent.keyDown(screen.getByLabelText("新增任务标签"), { key: "Enter" });
    expect(change).toHaveBeenCalledWith(["a", "b"]);
    fireEvent.click(screen.getByLabelText("移除标签 a"));
    expect(change).toHaveBeenCalledWith([]);
  });
  it("creates tasks with all tags and handles backend errors", async () => {
    const create = vi.fn().mockRejectedValue(new Error("invalid cron"));
    render(<ScheduleCreateDialog open scene="life" onCancel={vi.fn()} onCreate={create} />);
    fireEvent.change(screen.getByLabelText("任务名称"), { target: { value: "task" } });
    fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "prompt" } });
    fireEvent.change(screen.getByLabelText("新增任务标签"), { target: { value: "custom" } });
    fireEvent.click(screen.getByText("添加"));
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
