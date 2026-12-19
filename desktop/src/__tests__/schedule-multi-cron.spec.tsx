import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ScheduleJobDialog, type ScheduleJobLike, type ScheduleJobPatch } from "@ethan/shared/components/schedule-job-dialog";
import { ScheduleCreateDialog } from "@ethan/shared/components/schedule-create-dialog";
import { formatTrigger } from "@ethan/shared/lib/utils";
import { joinCronSegments, splitCronInput, validateCronExpr, validateCronSegments } from "@ethan/shared/lib/cron";

afterEach(cleanup);

describe("多时间段 cron 工具", () => {
  it("拆分与合并", () => {
    expect(splitCronInput("0 9 * * *")).toEqual(["0 9 * * *"]);
    expect(splitCronInput("0 9 * * *\n*/5 * * * *")).toEqual(["0 9 * * *", "*/5 * * * *"]);
    expect(splitCronInput([" 0 9 * * * ", ""])).toEqual(["0 9 * * *"]);
    expect(splitCronInput("")).toEqual([]);
    expect(joinCronSegments([" 0 9 * * * ", "*/5 * * * *"])).toBe("0 9 * * *\n*/5 * * * *");
    expect(joinCronSegments(["0 9 * * *"])).toBe("0 9 * * *");
  });

  it("formatTrigger 支持 or[...] 多段并集", () => {
    expect(formatTrigger("or[cron[hour='9-18', minute='*/5'], cron[hour='19-23', minute='0']]"))
      .toBe("9-18 点每 5 分钟 / 每天 19-23 点 整点");
    expect(formatTrigger("or[cron[hour='9', minute='0'], cron[day_of_week='mon', hour='10', minute='0']]"))
      .toBe("每天 09:00 / 每 周一 10:00");
  });

  it("formatTrigger 数字星期按 APScheduler 约定（0=周一 … 6=周日）", () => {
    expect(formatTrigger("cron[day_of_week='mon-fri', hour='9', minute='0']")).toBe("工作日 09:00");
    expect(formatTrigger("cron[day_of_week='0-4', hour='9', minute='0']")).toBe("工作日 09:00");
    expect(formatTrigger("cron[day_of_week='1-5', hour='9', minute='0']")).toBe("周二至周六 09:00");
    expect(formatTrigger("cron[day_of_week='0', hour='9', minute='0']")).toBe("每 周一 09:00");
    expect(formatTrigger("cron[day_of_week='6', hour='9', minute='0']")).toBe("每 周日 09:00");
    expect(formatTrigger("cron[day_of_week='sat,sun', hour='9', minute='0']")).toBe("周末 09:00");
  });

  it("校验单段表达式", () => {
    expect(validateCronExpr("0 9 * * mon-fri")).toBeNull();
    expect(validateCronExpr("*/5 9-18 * * *")).toBeNull();
    expect(validateCronExpr("0 9 last * *")).toBeNull();
    expect(validateCronExpr("0 9 * * 7")).toContain("星期 7");
    expect(validateCronExpr("0 9 * * 1,,2")).not.toBeNull();
    expect(validateCronExpr("0 9 * *")).toContain("5 段");
    expect(validateCronExpr("60 9 * * *")).not.toBeNull();
    expect(validateCronExpr("0 9 0 * *")).not.toBeNull();
    expect(validateCronExpr("0 9 */2 * *")).toBeNull();
    expect(validateCronExpr("0 9 5/10 * *")).toBeNull();
    expect(validateCronExpr("0 9 25/10 * *")).not.toBeNull();
  });

  it("检测多段重叠并跳过空段和非法段", () => {
    const overlap = validateCronSegments(["*/5 9-18 * * *", "0 9-18 * * *", ""]);
    expect(overlap.hasErrors).toBe(true);
    expect(overlap.overlaps).toHaveLength(1);
    expect(overlap.overlaps[0]).toMatchObject({ a: 0, b: 1 });
    expect(overlap.overlaps[0].message).toContain("时间段 1 与时间段 2 重叠");
    expect(overlap.errors).toEqual([null, null, null]);
    expect(validateCronSegments(["*/5 9-18 * * *", "0 19-23 * * *", ""]).hasErrors).toBe(false);
    // 空段不计错；非法段只报自身错误，不参与重叠判断
    const invalid = validateCronSegments(["0 9 * * *", "", "bad"]);
    expect(invalid.errors[0]).toBeNull();
    expect(invalid.errors[1]).toBeNull();
    expect(invalid.errors[2]).not.toBeNull();
    expect(invalid.overlaps).toEqual([]);
    // 星期/日历边界
    expect(validateCronSegments(["0 9 * * mon", "0 9 * * tue"]).hasErrors).toBe(false);
    expect(validateCronSegments(["0 9 * * 0", "0 9 * * mon"]).hasErrors).toBe(true);
    expect(validateCronSegments(["0 9 * * 1-5", "0 9 * * mon-fri"]).hasErrors).toBe(true);
    expect(validateCronSegments(["0 0 31 2 *", "0 0 1 1 *"]).hasErrors).toBe(false);
    expect(validateCronSegments(["0 9 last 2 *", "0 9 29 2 *"]).hasErrors).toBe(true);
  });
});

const job: ScheduleJobLike = {
  id: "j1",
  name: "多时段任务",
  next_run_time: null,
  prompt: "原内容",
  status: "active",
  trigger: "or[cron[hour='9-18', minute='*/5'], cron[hour='19-23', minute='0']]",
  cron: "*/5 9-18 * * *\n0 19-23 * * *",
  crons: ["*/5 9-18 * * *", "0 19-23 * * *"],
  session_id: "s1",
  scene: "work",
  tags: [],
  category: "recurring",
};

describe("ScheduleJobDialog 多时间段", () => {
  it("回显多段 cron 并通过加号追加、删除后保存", async () => {
    const update = vi.fn(async () => {});
    render(
      <ScheduleJobDialog open job={job} onOpenChange={vi.fn()} onUpdate={update}
        onUpdatePrompt={vi.fn()} onToggleStatus={vi.fn()} onTrigger={vi.fn()} triggering={false} />,
    );
    expect((screen.getByLabelText("定时规则") as HTMLInputElement).value).toBe("*/5 9-18 * * *");
    expect((screen.getByLabelText("定时规则 2") as HTMLInputElement).value).toBe("0 19-23 * * *");
    expect(screen.getByText("9-18 点每 5 分钟 / 每天 19-23 点 整点")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "添加时间段" }));
    fireEvent.change(screen.getByLabelText("定时规则 3"), { target: { value: "30 8 * * 1-5" } });
    fireEvent.click(screen.getByLabelText("删除时间段 2"));
    fireEvent.click(screen.getByText("保存"));
    await waitFor(() => expect(update).toHaveBeenCalledWith("j1", expect.objectContaining({
      cron: "*/5 9-18 * * *\n30 8 * * 1-5",
      crons: ["*/5 9-18 * * *", "30 8 * * 1-5"],
    })));
  });

  it("单段旧任务仅改 cron 时保持原报文", async () => {
    const update = vi.fn(async () => {});
    render(
      <ScheduleJobDialog open job={{ ...job, trigger: "cron[hour='9', minute='0']", cron: "0 9 * * *", crons: undefined }}
        onOpenChange={vi.fn()} onUpdate={update} onUpdatePrompt={vi.fn()}
        onToggleStatus={vi.fn()} onTrigger={vi.fn()} triggering={false} />,
    );
    expect((screen.getByLabelText("定时规则") as HTMLInputElement).value).toBe("0 9 * * *");
    fireEvent.change(screen.getByLabelText("定时规则"), { target: { value: "0 10 * * *" } });
    fireEvent.click(screen.getByText("保存"));
    await waitFor(() => expect(update).toHaveBeenCalledWith("j1", expect.objectContaining({
      cron: "0 10 * * *", crons: ["0 10 * * *"],
    })));
  });

  it("重叠时间段提示且禁止保存，改掉后可保存", async () => {
    const update = vi.fn(async () => {});
    render(
      <ScheduleJobDialog open job={{ ...job, cron: "0 9 * * *", crons: ["0 9 * * *"] }}
        onOpenChange={vi.fn()} onUpdate={update} onUpdatePrompt={vi.fn()}
        onToggleStatus={vi.fn()} onTrigger={vi.fn()} triggering={false} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "添加时间段" }));
    fireEvent.change(screen.getByLabelText("定时规则 2"), { target: { value: "0 9 * * mon" } });
    expect(screen.getByRole("alert")).toHaveTextContent("时间段 1 与时间段 2 重叠");
    const save = screen.getByText("保存") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(save);
    expect(update).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("定时规则 2"), { target: { value: "0 10 * * *" } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(save.disabled).toBe(false);
  });

  it("非法表达式即时提示并禁止保存", async () => {
    const update = vi.fn(async () => {});
    render(
      <ScheduleJobDialog open job={job} onOpenChange={vi.fn()} onUpdate={update}
        onUpdatePrompt={vi.fn()} onToggleStatus={vi.fn()} onTrigger={vi.fn()} triggering={false} />,
    );
    fireEvent.change(screen.getByLabelText("定时规则"), { target: { value: "0 9 * * 7" } });
    expect(screen.getByText(/星期 7/)).toBeTruthy();
    expect((screen.getByLabelText("定时规则") as HTMLInputElement).getAttribute("aria-invalid")).toBe("true");
    expect((screen.getByText("保存") as HTMLButtonElement).disabled).toBe(true);
  });

  it("操作按钮与取消/保存同处 DialogFooter，操作按钮在左", async () => {
    render(
      <ScheduleJobDialog open job={job} onOpenChange={vi.fn()} onUpdate={vi.fn()}
        onUpdatePrompt={vi.fn()} onToggleStatus={vi.fn()} onTrigger={vi.fn()}
        onOpenSession={vi.fn()} onFindInList={vi.fn()} triggering={false} />,
    );
    const footer = document.querySelector('[data-slot="dialog-footer"]');
    expect(footer).toBeTruthy();
    for (const label of ["暂停", "立即触发", "查看对话", "在任务列表中定位", "取消", "保存"]) {
      expect(footer?.textContent).toContain(label);
    }
    expect(document.querySelector("[data-slot='dialog-content'] [data-slot='dialog-footer']")).toBeTruthy();
  });

  it("未改多个时间段时不提交 cron/crons", async () => {
    const update = vi.fn(async (_id: string, _patch: ScheduleJobPatch) => {});
    render(
      <ScheduleJobDialog open job={job} onOpenChange={vi.fn()} onUpdate={update}
        onUpdatePrompt={vi.fn()} onToggleStatus={vi.fn()} onTrigger={vi.fn()} triggering={false} />,
    );
    fireEvent.click(screen.getByText("保存"));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update.mock.calls[0][1]).not.toHaveProperty("cron");
    expect(update.mock.calls[0][1]).not.toHaveProperty("crons");
  });
});

describe("ScheduleCreateDialog 多时间段", () => {
  it("加号添加时间段并提交多段", async () => {
    const create = vi.fn(async () => {});
    render(<ScheduleCreateDialog open scene="work" onCancel={vi.fn()} onCreate={create} />);
    fireEvent.change(screen.getByLabelText("任务名称"), { target: { value: "巡检" } });
    fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "看看服务" } });
    fireEvent.change(screen.getByLabelText("定时规则"), { target: { value: "*/5 9-18 * * *" } });
    fireEvent.click(screen.getByRole("button", { name: "添加时间段" }));
    fireEvent.change(screen.getByLabelText("定时规则 2"), { target: { value: "0 19-23 * * *" } });
    fireEvent.click(screen.getByText("创建"));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      title: "巡检", cron: "*/5 9-18 * * *\n0 19-23 * * *",
      crons: ["*/5 9-18 * * *", "0 19-23 * * *"],
    })));
  });

  it("重叠时间段提示并禁用创建按钮", async () => {
    const create = vi.fn(async () => {});
    render(<ScheduleCreateDialog open scene="work" onCancel={vi.fn()} onCreate={create} />);
    fireEvent.change(screen.getByLabelText("任务名称"), { target: { value: "巡检" } });
    fireEvent.change(screen.getByLabelText("任务内容"), { target: { value: "看看服务" } });
    fireEvent.change(screen.getByLabelText("定时规则"), { target: { value: "0 9 * * *" } });
    fireEvent.click(screen.getByRole("button", { name: "添加时间段" }));
    fireEvent.change(screen.getByLabelText("定时规则 2"), { target: { value: "0 9 * * mon" } });
    expect(screen.getByRole("alert")).toHaveTextContent("重叠");
    const createButton = screen.getByText("创建") as HTMLButtonElement;
    expect(createButton.disabled).toBe(true);
    fireEvent.click(createButton);
    expect(create).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("定时规则 2"), { target: { value: "30 10 * * mon" } });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(createButton.disabled).toBe(false);
  });
});
