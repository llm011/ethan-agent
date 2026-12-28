import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

const updater = {
  state: "downloading",
  update: { version: "1.2.3" },
  progress: 42,
  error: null,
  installNow: vi.fn(),
  dismiss: vi.fn(),
};

vi.mock("@/lib/use-updater", () => ({
  useUpdater: () => updater,
}));

import { UpdateToast } from "@/components/update-toast";

afterEach(cleanup);

describe("UpdateToast 下载进度", () => {
  it("使用共享 Progress 暴露 progressbar 和百分比", () => {
    render(<UpdateToast />);
    const bar = screen.getByRole("progressbar", { name: "正在下载桌面更新" });
    expect(bar).toHaveAttribute("aria-valuenow", "42");
    expect(bar).toHaveAttribute("aria-valuetext", "42%");
    expect(screen.getByText("42%")).toBeTruthy();
  });
});
