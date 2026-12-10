import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
const mocks = vi.hoisted(() => ({ fetchPlugins: vi.fn(), removePlugin: vi.fn(), success: vi.fn(), error: vi.fn() }));
vi.mock("@/lib/api", () => ({ fetchPlugins: mocks.fetchPlugins, removePlugin: mocks.removePlugin, addPlugin: vi.fn(), restartServer: vi.fn() }));
vi.mock("@ethan/shared/components/toaster", () => ({ toast: { success: mocks.success, error: mocks.error } }));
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
}
