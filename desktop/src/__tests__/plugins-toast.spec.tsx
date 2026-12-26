import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
const mocks = vi.hoisted(() => ({ fetchPlugins: vi.fn(), removePlugin: vi.fn(), addPlugin: vi.fn(), fetchPluginInstallStatus: vi.fn(), success: vi.fn(), error: vi.fn() }));
vi.mock("@/lib/api", () => ({ fetchPlugins: mocks.fetchPlugins, removePlugin: mocks.removePlugin, addPlugin: mocks.addPlugin, fetchPluginInstallStatus: mocks.fetchPluginInstallStatus, restartServer: vi.fn() }));
vi.mock("@ethan/shared/components/toaster", () => ({ toast: { success: mocks.success, error: mocks.error } }));
// 插件页会渲染 LarkAgentX 卡片，卡片里用了两端各自的路由 hook；测试里给最小替身。
vi.mock("react-router-dom", () => ({ useNavigate: () => vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
import { PluginsTab as Desktop } from "../components/settings/plugins-tab";
import { PluginsTab as Web } from "../../../web/components/settings/plugins-tab";
afterEach(() => { cleanup(); vi.clearAllMocks(); });
for (const [name, Component] of [["Desktop", Desktop], ["Web", Web]] as const) {
  it(`${name} removal failure uses toast without top banner`, async () => {
    mocks.fetchPlugins.mockResolvedValue([{ name: "companion-listen", label: "陪伴倾听", description: "", category: "preset", status: "enabled", fields: [], current_values: {} }]);
    mocks.removePlugin.mockResolvedValue({ ok: false, message: "移除失败", restart_required: false });
    render(<Component />);
    fireEvent.click(await screen.findByText("移除"));
    await waitFor(() => expect(mocks.error).toHaveBeenCalledWith("移除失败"));
    expect(screen.queryByText("移除失败")).toBeNull();
  });
  it(`${name} removal succeeds and refreshes list`, async () => {
    mocks.fetchPlugins.mockResolvedValue([{ name: "companion-listen", label: "陪伴倾听", description: "", category: "preset", status: "enabled", fields: [], current_values: {} }]);
    mocks.removePlugin.mockResolvedValue({ ok: true, message: "已移除", restart_required: true });
    render(<Component />);
    fireEvent.click(await screen.findByText("移除"));
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("已移除"));
    expect(mocks.fetchPlugins).toHaveBeenCalledTimes(2);
  });
  it(`${name} removal does not show install progress or poll install status`, async () => {
    let resolveRemove: (v: unknown) => void = () => {};
    mocks.removePlugin.mockImplementationOnce(() => new Promise((r) => { resolveRemove = r; }));
    mocks.fetchPlugins.mockResolvedValue([{ name: "companion-listen", label: "陪伴倾听", description: "", category: "preset", status: "enabled", fields: [], current_values: {} }]);
    render(<Component />);
    fireEvent.click(await screen.findByText("移除"));
    expect(screen.queryByText(/正在启用并安装/)).toBeNull();
    expect(mocks.fetchPluginInstallStatus).not.toHaveBeenCalled();
    resolveRemove({ ok: true, message: "已移除", restart_required: false });
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("已移除"));
  });

  it(`${name} enable shows install progress with the packages being installed`, async () => {
    let resolveAdd: (v: unknown) => void = () => {};
    mocks.addPlugin.mockImplementationOnce(() => new Promise((r) => { resolveAdd = r; }));
    mocks.fetchPlugins.mockResolvedValue([{
      name: "computer-use", label: "桌面自动化", description: "x", category: "preset",
      status: "not_installed", fields: [], current_values: {},
      install_hint: "将安装 Python 依赖：cua-computer（可能需要几分钟）",
    }]);
    render(<Component />);
    // exact 匹配插件卡片的「启用」按钮：同一页的 LarkAgentX 卡片还有一个「安装并启用」按钮
    fireEvent.click(await screen.findByRole("button", { name: "启用" }));
    // 等待接口返回期间：按钮变「安装中…」，卡片出现具体安装内容与计时提示
    expect(await screen.findByText("安装中…")).toBeTruthy();
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.getByText(/将安装 Python 依赖：cua-computer/)).toBeTruthy();
    expect(screen.getByText(/已等待/)).toBeTruthy();
    resolveAdd({ ok: true, message: "插件 computer-use 已安装", restart_required: true });
    await waitFor(() => expect(mocks.success).toHaveBeenCalled());
  });

  it(`${name} streams install logs and can collapse them`, async () => {
    let resolveAdd: (v: unknown) => void = () => {};
    mocks.addPlugin.mockImplementationOnce(() => new Promise((r) => { resolveAdd = r; }));
    mocks.fetchPluginInstallStatus.mockResolvedValue({ running: true, phase: "安装中", logs: ["安装 Python 包: cua-computer", "下载中"], error: null, started_at: null, finished_at: null });
    mocks.fetchPlugins.mockResolvedValue([{
      name: "computer-use", label: "桌面自动化", description: "x", category: "preset",
      status: "not_installed", fields: [], current_values: {},
    }]);
    render(<Component />);
    // exact 匹配插件卡片的「启用」按钮：同一页的 LarkAgentX 卡片还有一个「安装并启用」按钮
    fireEvent.click(await screen.findByRole("button", { name: "启用" }));
    expect(await screen.findByText(/安装 Python 包: cua-computer/)).toBeTruthy();
    expect(screen.getByText(/下载中/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "收起日志" }));
    expect(screen.queryByText(/安装 Python 包: cua-computer/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "展开日志" }));
    expect(await screen.findByText(/安装 Python 包: cua-computer/)).toBeTruthy();
    resolveAdd({ ok: true, message: "已安装", restart_required: true });
    await waitFor(() => expect(mocks.success).toHaveBeenCalled());
  });

  it(`${name} lark-channel enabled shows 停用 and calls removePlugin`, async () => {
    mocks.fetchPlugins.mockResolvedValue([{
      name: "lark-channel", label: "飞书渠道依赖", description: "", category: "preset",
      status: "enabled", fields: [], current_values: {},
    }]);
    mocks.removePlugin.mockResolvedValue({
      ok: true, message: "飞书渠道已停用（已断开与飞书的长连接，本机依赖与凭证保留）", restart_required: false,
    });
    render(<Component />);
    expect(screen.queryByText("移除")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "停用" }));
    await waitFor(() => expect(mocks.removePlugin).toHaveBeenCalledWith("lark-channel"));
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith(
      "飞书渠道已停用（已断开与飞书的长连接，本机依赖与凭证保留）",
    ));
    expect(mocks.fetchPlugins).toHaveBeenCalledTimes(2);
  });

  it(`${name} lark-channel disabled shows 已停用 and re-enables via addPlugin`, async () => {
    mocks.fetchPlugins.mockResolvedValue([{
      name: "lark-channel", label: "飞书渠道依赖", description: "", category: "preset",
      status: "disabled", fields: [], current_values: {},
      install_hint: "将重新连接飞书渠道（保留本机依赖与凭证）",
    }]);
    mocks.addPlugin.mockResolvedValue({
      ok: true, message: "飞书渠道已启用（已连接飞书）", restart_required: false,
    });
    render(<Component />);
    expect(await screen.findByText("已停用")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "启用" }));
    expect(await screen.findByText("启用中…")).toBeTruthy();
    await waitFor(() => expect(mocks.addPlugin).toHaveBeenCalledWith("lark-channel"));
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("飞书渠道已启用（已连接飞书）"));
  });
}
