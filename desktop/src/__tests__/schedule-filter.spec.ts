import { describe, expect, it } from "vitest";
import { filterScheduleJobs } from "@ethan/shared/lib/schedule-filter";

const jobs = [
  { name: "每日日报", prompt: "整理工作进度" },
  { name: "Weekly Review", prompt: "整理记忆和预算" },
  { name: "Literal [task]", prompt: "" },
];

describe("frontend schedule filter", () => {
  it("matches names and contents immediately, ignoring case and outer spaces", () => {
    expect(filterScheduleJobs(jobs, "日报")).toEqual([jobs[0]]);
    expect(filterScheduleJobs(jobs, "  review  ")).toEqual([jobs[1]]);
    expect(filterScheduleJobs(jobs, "预算")).toEqual([jobs[1]]);
    expect(filterScheduleJobs(jobs, "整理")).toHaveLength(2);
  });
  it("treats regex punctuation literally and reports no matches", () => {
    expect(filterScheduleJobs(jobs, "[task]")).toEqual([jobs[2]]);
    expect(filterScheduleJobs(jobs, ".*")).toEqual([]);
  });
  it("clearing restores original tasks without mutating source", () => {
    filterScheduleJobs(jobs, "预算");
    expect(filterScheduleJobs(jobs, "   ")).toBe(jobs);
    expect(jobs).toHaveLength(3);
  });
});
