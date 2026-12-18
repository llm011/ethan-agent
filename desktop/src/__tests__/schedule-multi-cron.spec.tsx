import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ScheduleJobDialog, type ScheduleJobLike, type ScheduleJobPatch } from "@ethan/shared/components/schedule-job-dialog";
import { ScheduleCreateDialog } from "@ethan/shared/components/schedule-create-dialog";
import { formatTrigger } from "@ethan/shared/lib/utils";
import { joinCronSegments, splitCronInput } from "@ethan/shared/lib/cron";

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
});
