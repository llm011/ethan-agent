import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mocks = vi.hoisted(() => ({
  fetchChannels: vi.fn(),
  patchChannel: vi.fn(),
  fetchLarkDepsStatus: vi.fn(),
  installLarkDeps: vi.fn(),
  restartServer: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  fetchChannels: mocks.fetchChannels,
  patchChannel: mocks.patchChannel,
  fetchLarkDepsStatus: mocks.fetchLarkDepsStatus,
  installLarkDeps: mocks.installLarkDeps,
  restartServer: mocks.restartServer,
}));
vi.mock("@/lib/api-base", () => ({ getServerUrl: () => "http://127.0.0.1:8900" }));

import { ChannelsTab as DesktopChannelsTab } from "../components/settings/channels-tab";
import { ChannelsTab as WebChannelsTab } from "../../../web/components/settings/channels-tab";

const larkChannel = {
  id: "lark",
  name: "飞书 (Feishu/Lark)",
  enabled: false,
  config: { app_id: "", app_secret: "" },
};

function wechatChannel(overrides: Record<string, unknown> = {}) {
  return {
    id: "wechat",
    name: "微信 (WeChat iLink)",
    enabled: false,
    config: { enabled: false, logged_in: false, bot_id: "", ...overrides },
  };
}

function depsStatus(overrides: Record<string, unknown> = {}) {
  return {
    lark_oapi_installed: false,
    lark_cli_installed: false,
    lark_cli_app_synced: false,
    lark_cli_app_matches: false,
    installing: false,
    last_error: "",
    last_run_at: "",
    installed_by: "",
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

for (const [name, Component] of [["Desktop", DesktopChannelsTab], ["Web", WebChannelsTab]] as const) {
  it(`${name} wechat panel shows login state and terminal hint when logged out`, async () => {
    mocks.fetchChannels.mockResolvedValue([larkChannel, wechatChannel({ logged_in: false })]);
    mocks.fetchLarkDepsStatus.mockResolvedValue(depsStatus());
    mocks.patchChannel.mockResolvedValue(undefined);

    render(<Component />);
    fireEvent.click(await screen.findByText("微信 (WeChat iLink)"));

    // 空 fields 不再是空白面板：显示登录状态、Bot ID 与扫码提示
    expect(await screen.findByText("启用微信渠道")).toBeTruthy();
    expect(screen.getAllByText("未登录").length).toBeGreaterThan(0);
    expect(screen.getByText("—")).toBeTruthy();
    expect(screen.getByText(/ethan channel add wechat/)).toBeTruthy();
    expect(screen.getByText("启用微信渠道")).toBeTruthy();

    // 未登录时直接禁用启用复选框，并提示需先扫码登录
    const checkbox = screen.getByRole("checkbox"); // 共享 Checkbox：span[role=checkbox]，禁用态在 data-disabled / aria-disabled
    expect(checkbox).toHaveAttribute("data-disabled", "");
    expect(screen.getByText(/需先扫码登录/)).toBeTruthy();
    expect(screen.queryByText("已保存")).toBeNull();
  });

  it(`${name} lark channel with saved credentials shows 已停用 when disabled`, async () => {
    mocks.fetchChannels.mockResolvedValue([
      {
        ...larkChannel,
        enabled: false,
        config: { app_id: "cli_xxx", app_secret: "secret" },
      },
    ]);
    mocks.fetchLarkDepsStatus.mockResolvedValue(depsStatus());

    render(<Component />);
    expect(await screen.findByText("已停用")).toBeTruthy();
    expect(screen.queryByText("未配置")).toBeNull();
  });

  it(`${name} wechat logged out never sends enabled=true for stale config`, async () => {
    // 配置里残留 enabled=true 但凭证已失效：复选框禁用，保存也不会把 true 发出去
    mocks.fetchChannels.mockResolvedValue([
      larkChannel,
      wechatChannel({ enabled: false, logged_in: false }),
    ]);
    mocks.fetchLarkDepsStatus.mockResolvedValue(depsStatus());
    mocks.patchChannel.mockResolvedValue(undefined);

    render(<Component />);
    fireEvent.click(await screen.findByText("微信 (WeChat iLink)"));
    const checkbox = screen.getByRole("checkbox");
    expect(checkbox).toHaveAttribute("data-disabled", "");
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(mocks.patchChannel).toHaveBeenCalledWith("wechat", { enabled: false }));
    expect(mocks.patchChannel).not.toHaveBeenCalledWith("wechat", { enabled: true });
  });

  it(`${name} wechat logged in saves enabled flag and shows restart banner`, async () => {
    mocks.fetchChannels
      .mockResolvedValueOnce([larkChannel, wechatChannel({ logged_in: true, bot_id: "bot-1" })])
      .mockResolvedValue([larkChannel, wechatChannel({ enabled: true, logged_in: true, bot_id: "bot-1" })]);
    mocks.fetchLarkDepsStatus.mockResolvedValue(depsStatus());
    mocks.patchChannel.mockResolvedValue(undefined);

    render(<Component />);
    fireEvent.click(await screen.findByText("微信 (WeChat iLink)"));

    expect(await screen.findByText("启用微信渠道")).toBeTruthy();
    expect(screen.getAllByText("已登录").length).toBeGreaterThan(0);
    expect(screen.getByText("bot-1")).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() =>
      expect(mocks.patchChannel).toHaveBeenCalledWith("wechat", { enabled: true })
    );
    expect(await screen.findByText("配置已更新，重启后才会生效")).toBeTruthy();
    expect(screen.getByRole("button", { name: /重启并生效/ })).toBeTruthy();
  });

  it(`${name} restart button calls restartServer and polls health`, { timeout: 15000 }, async () => {
    mocks.fetchChannels.mockResolvedValue([
      larkChannel,
      wechatChannel({ logged_in: true, bot_id: "bot-1" }),
    ]);
    mocks.fetchLarkDepsStatus.mockResolvedValue(depsStatus());
    mocks.patchChannel.mockResolvedValue(undefined);
    mocks.restartServer.mockResolvedValue({ ok: true, message: "restarting" });
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal("fetch", fetchMock);

    render(<Component />);
    fireEvent.click(await screen.findByText("微信 (WeChat iLink)"));
    // 保存一次触发出 restartNeeded 提示条
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(mocks.patchChannel).toHaveBeenCalledWith("wechat", { enabled: true }));
    fireEvent.click(await screen.findByRole("button", { name: /重启并生效/ }));
    await waitFor(() => expect(mocks.restartServer).toHaveBeenCalled());
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("http://127.0.0.1:8900/api/health"), { timeout: 6000 });
    // 重启完成后提示服务已重启，且不再显示「重启并生效」按钮
    await waitFor(() => expect(screen.getByText("服务已重启")).toBeTruthy(), { timeout: 6000 });
    expect(screen.queryByRole("button", { name: /重启并生效/ })).toBeNull();
  });
}
