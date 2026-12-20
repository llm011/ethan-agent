import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({
  fetchPlugins: vi.fn(),
  fetchStructuredMemoriesPage: vi.fn(),
  fetchDailySummariesPage: vi.fn(),
  forgetStructuredMemory: vi.fn(),
  triggerStructuredConsolidation: vi.fn(),
  updateStructuredMemory: vi.fn(),
  wakeStructuredMemory: vi.fn(),
}));
vi.mock("@/lib/api", () => api);
vi.mock("@/components/header-fillet", () => ({ HeaderFillet: () => null }));
vi.mock("@ethan/shared/ui/scroll-area", () => ({ ScrollArea: ({ children }: any) => <div>{children}</div> }));
vi.mock("@ethan/shared/components/confirm-dialog", () => ({ ConfirmDialog: () => null }));
vi.mock("@ethan/shared/components/wysiwyg-markdown-editor", () => ({ WysiwygMarkdownEditor: () => null }));

import { MemoryView as Desktop } from "../components/memory-view";
import { MemoryView as Web } from "../../../web/components/memory-view";

const emptyPage = { items: [], total: 0, limit: 50, offset: 0 };

for (const [name, Component] of [["Desktop", Desktop], ["Web", Web]] as const) {
  describe(`${name} memory tabs`, () => {
    beforeEach(() => {
      vi.clearAllMocks();
      api.fetchPlugins.mockResolvedValue([]);
      api.fetchStructuredMemoriesPage.mockResolvedValue(emptyPage);
      api.fetchDailySummariesPage.mockResolvedValue(emptyPage);
    });
    afterEach(cleanup);

    it("hides the companion tab and drops the old 苏念 naming when companion-listen is not enabled", async () => {
      api.fetchPlugins.mockResolvedValue([{ name: "companion-listen", label: "陪伴倾听", status: "not_installed" }]);
      render(<Component />);
      await screen.findByRole("button", { name: "个人信息" });
      await waitFor(() => expect(api.fetchPlugins).toHaveBeenCalled());
      expect(screen.queryByRole("button", { name: "陪伴倾听" })).toBeNull();
      expect(screen.queryByRole("button", { name: "苏念记忆" })).toBeNull();
      expect(screen.getByRole("button", { name: "每日摘要" })).toBeInTheDocument();
      // 默认仍停在普通域的个人信息 tab
      await waitFor(() => expect(api.fetchStructuredMemoriesPage).toHaveBeenCalledWith(expect.objectContaining({
        type: "personal_information",
        domain: "general",
      })));
    });

    it("shows the renamed companion tab when companion-listen is enabled", async () => {
      api.fetchPlugins.mockResolvedValue([{ name: "companion-listen", label: "陪伴倾听", status: "enabled" }]);
      render(<Component />);
      const tab = await screen.findByRole("button", { name: "陪伴倾听" });
      expect(tab).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "苏念记忆" })).toBeNull();
    });

    it("defaults to personal if plugins request fails", async () => {
      api.fetchPlugins.mockRejectedValue(new Error("offline"));
      render(<Component />);
      await screen.findByRole("button", { name: "个人信息" });
      await waitFor(() => expect(api.fetchPlugins).toHaveBeenCalled());
      expect(screen.queryByRole("button", { name: "陪伴倾听" })).toBeNull();
    });
  });
}
