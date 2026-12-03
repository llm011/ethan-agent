import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({ fetchKnowledge: vi.fn(), searchKnowledge: vi.fn(), readKnowledge: vi.fn(), addKnowledge: vi.fn(), updateKnowledge: vi.fn(), deleteKnowledge: vi.fn() }));
const routing = vi.hoisted(() => ({ params: new URLSearchParams(), replace: vi.fn(), setParams: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("next/navigation", () => ({ useSearchParams: () => routing.params, useRouter: () => ({ replace: routing.replace }) }));
vi.mock("react-router-dom", () => ({ useSearchParams: () => [routing.params, routing.setParams] }));
vi.mock("@ethan/shared/components/md-editor", () => ({ MdEditor: ({ value, onChange }: any) => <textarea aria-label="正文" value={value} onChange={e => onChange(e.target.value)} /> }));
vi.mock("@ethan/shared/ui/scroll-area", () => ({ ScrollArea: ({ children }: any) => <div>{children}</div> }));
vi.mock("@ethan/shared/components/confirm-dialog", () => ({ ConfirmDialog: ({ open, onConfirm }: any) => open ? <button onClick={onConfirm}>确认删除</button> : null }));
import { KnowledgeView as Desktop } from "../components/knowledge-view";
import { KnowledgeView as Web } from "../../../web/components/knowledge-view";

const result = { source: "/目录/a &+#%.md", title: "知识 A", content: "搜索证据片段", tags: [], ref: "opaque:+#%ref" };
const full = { ...result, content: "完整正文，不是证据" };
for (const [name, Component] of [["Desktop", Desktop], ["Web", Web]] as const) {
  describe(`${name} knowledge UI`, () => {
    beforeEach(() => {
      vi.clearAllMocks();
      routing.params = new URLSearchParams();
      api.fetchKnowledge.mockResolvedValue([result]);
      api.searchKnowledge.mockResolvedValue([result]);
      api.readKnowledge.mockResolvedValue(full);
      api.updateKnowledge.mockResolvedValue(undefined);
      api.addKnowledge.mockResolvedValue(undefined);
      api.deleteKnowledge.mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn().mockResolvedValue(undefined) } });
    });
    afterEach(cleanup);
    it("defaults to hybrid, previews evidence, reads full body before editing, copies ref and keeps CRUD", async () => {
      render(<Component />);
      await screen.findByText("知识 A");
      expect(api.fetchKnowledge).toHaveBeenCalled();
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "查询" } });
      await waitFor(() => expect(api.searchKnowledge).toHaveBeenCalledWith("查询", 10, "hybrid"));
      await screen.findByText("搜索证据片段");
      fireEvent.click(screen.getByText("混合检索"));
      await waitFor(() => expect(api.searchKnowledge).toHaveBeenCalledWith("查询", 10, "keyword"));
      fireEvent.click(await screen.findByText("知识 A"));
      await waitFor(() => expect(screen.getByLabelText("正文")).toHaveValue(full.content));
      expect(api.readKnowledge).toHaveBeenCalledWith(result.ref);
      fireEvent.click(screen.getByText("复制引用"));
      await screen.findByText("已复制");
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(result.ref);
      fireEvent.click(screen.getByText("编辑"));
      expect(screen.getByLabelText("正文")).toHaveValue(full.content);
      fireEvent.change(screen.getByLabelText("正文"), { target: { value: "修改正文" } });
      fireEvent.click(screen.getByText("保存"));
      await waitFor(() => expect(api.updateKnowledge).toHaveBeenCalledWith(result.source, { title: result.title, content: "修改正文", tags: [] }));
      await screen.findByText("编辑");
      fireEvent.click(screen.getByText("删除"));
      fireEvent.click(screen.getByText("确认删除"));
      await waitFor(() => expect(api.deleteKnowledge).toHaveBeenCalledWith(result.source));
      fireEvent.click(screen.getByTitle("添加知识"));
      fireEvent.change(screen.getByPlaceholderText("Title"), { target: { value: "新条目" } });
      fireEvent.change(screen.getByLabelText("正文"), { target: { value: "新正文" } });
      fireEvent.click(screen.getByText("保存"));
      await waitFor(() => expect(api.addKnowledge).toHaveBeenCalledWith({ title: "新条目", content: "新正文", tags: [] }));
    });
    it("blocks snippet editing on detail failure and retries", async () => {
      api.readKnowledge.mockRejectedValueOnce(new Error("Not found"));
      render(<Component />);
      fireEvent.click(await screen.findByText("知识 A"));
      await screen.findByText("Not found");
      expect(screen.getByText("编辑").closest("button")).toBeDisabled();
      expect(screen.queryByLabelText("正文")).toBeNull();
      fireEvent.click(screen.getByText("重试"));
      await waitFor(() => expect(screen.getByLabelText("正文")).toHaveValue(full.content));
    });
    it("does not let a pending read replace the add form", async () => {
      let resolve!: (item: typeof full) => void;
      api.readKnowledge.mockReturnValueOnce(new Promise(r => { resolve = r; }));
      render(<Component />);
      fireEvent.click(await screen.findByText("知识 A"));
      expect(screen.getByText("编辑").closest("button")).toBeDisabled();
      fireEvent.click(screen.getByTitle("添加知识"));
      await act(async () => resolve(full));
      expect(screen.getByPlaceholderText("Title")).toHaveValue("");
      expect(screen.getByLabelText("正文")).toHaveValue("");
    });
    it("reads deep-linked raw source even when list is empty", async () => {
      routing.params = new URLSearchParams({ source: result.source });
      api.fetchKnowledge.mockResolvedValue([]);
      render(<Component />);
      await waitFor(() => expect(api.readKnowledge).toHaveBeenCalledWith(result.source));
      await waitFor(() => expect(screen.getByLabelText("正文")).toHaveValue(full.content));
    });
  });
}
