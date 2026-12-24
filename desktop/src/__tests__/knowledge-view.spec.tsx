import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const api = vi.hoisted(() => ({ fetchPlugins: vi.fn(), fetchKnowledge: vi.fn(), searchKnowledgeWithStatus: vi.fn(), readKnowledge: vi.fn(), addKnowledge: vi.fn(), updateKnowledge: vi.fn(), deleteKnowledge: vi.fn() }));
const routing = vi.hoisted(() => ({ params: new URLSearchParams(), replace: vi.fn(), setParams: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("next/navigation", () => ({ useSearchParams: () => routing.params, useRouter: () => ({ replace: routing.replace }) }));
vi.mock("react-router-dom", () => ({ useSearchParams: () => [routing.params, routing.setParams] }));
vi.mock("@ethan/shared/components/wysiwyg-markdown-editor", () => ({ WysiwygMarkdownEditor: ({ value, onChange }: any) => <textarea aria-label="正文" value={value} onChange={e => onChange(e.target.value)} /> }));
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
      api.fetchPlugins.mockResolvedValue([]);
      api.fetchKnowledge.mockResolvedValue([result]);
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [result] });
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
      await waitFor(() => expect(api.searchKnowledgeWithStatus).toHaveBeenCalledWith("查询", 10, "hybrid"));
      await screen.findByText("搜索证据片段");
      fireEvent.click(screen.getByText("混合检索"));
      await waitFor(() => expect(api.searchKnowledgeWithStatus).toHaveBeenCalledWith("查询", 10, "keyword"));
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
    it.each(["refreshing", "building"] as const)("shows %s results and only refreshes manually until ready", async state => {
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [result], index_status: { state, may_be_stale: true, error: "" } });
      render(<Component />);
      await screen.findByText("知识 A");
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "查询" } });
      await screen.findByText(/搜索结果可能不是最新/);
      expect(screen.getByText("搜索证据片段")).toBeInTheDocument();
      const calls = api.searchKnowledgeWithStatus.mock.calls.length;
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 500)); });
      expect(api.searchKnowledgeWithStatus).toHaveBeenCalledTimes(calls);
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [result], index_status: { state: "ready", may_be_stale: false, error: "" } });
      fireEvent.click(screen.getByText("再次搜索"));
      await waitFor(() => expect(screen.queryByText(/搜索结果可能不是最新/)).toBeNull());
      expect(api.searchKnowledgeWithStatus).toHaveBeenCalledTimes(calls + 1);
    });
    it.each(["building", "refreshing", "failed"] as const)("does not claim no matches for an empty %s index", async state => {
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [], index_status: { state, may_be_stale: false, error: state === "failed" ? "读取失败" : "" } });
      render(<Component />);
      await screen.findByText("知识 A");
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "查询" } });
      await screen.findByText(state === "failed" ? "索引同步失败，暂无法确认匹配结果" : "索引尚未同步完成，请稍后再次搜索");
      expect(screen.queryByText("无匹配结果")).toBeNull();
      expect(screen.queryByText("暂无知识条目")).toBeNull();
      if (state === "failed") expect(screen.getByRole("alert")).toHaveTextContent("读取失败");
    });
    it("keeps old results on sync failure and clears status when search is cleared", async () => {
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [result], index_status: { state: "failed", may_be_stale: true, error: "磁盘错误" } });
      render(<Component />);
      await screen.findByText("知识 A");
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "查询" } });
      await screen.findByText(/磁盘错误/);
      expect(screen.getByText("搜索证据片段")).toBeInTheDocument();
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "" } });
      expect(screen.queryByText(/磁盘错误/)).toBeNull();
      expect(screen.queryByText("再次搜索")).toBeNull();
    });
    it("supports Enter to search again and a legacy empty response", async () => {
      api.searchKnowledgeWithStatus.mockResolvedValue({ results: [] });
      render(<Component />);
      await screen.findByText("知识 A");
      fireEvent.change(screen.getByPlaceholderText("搜索..."), { target: { value: "查询" } });
      await screen.findByText("无匹配结果");
      const calls = api.searchKnowledgeWithStatus.mock.calls.length;
      fireEvent.keyDown(screen.getByPlaceholderText("搜索..."), { key: "Enter" });
      await waitFor(() => expect(api.searchKnowledgeWithStatus).toHaveBeenCalledTimes(calls + 1));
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
    it("opens a folder as a preview card grid and navigates nested folders", async () => {
      api.fetchKnowledge.mockResolvedValue([
        { source: "/vault/work/note.md", title: "团队笔记", content: "这是一段用于卡片预览的正文", tags: ["work"] },
        { source: "/vault/work/people/a.md", title: "人物甲", content: "人物简介正文", tags: ["work/people"] },
      ]);
      render(<Component />);
      const folder = await screen.findByText("work");
      fireEvent.click(folder);
      // 目录卡片展示项目数与叠放预览内容
      expect(await screen.findByText("1 个文件夹 · 1 项")).toBeInTheDocument();
      expect(screen.getAllByText("人物甲").length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText(/这是一段用于卡片预览的正文/)).toBeInTheDocument();
      fireEvent.click(screen.getByTitle("打开 people"));
      await screen.findByText("人物简介正文");
      expect(screen.getByTitle("打开 人物甲")).toBeInTheDocument();
      fireEvent.click(screen.getByTitle("返回上一级"));
      await screen.findByText("1 个文件夹 · 1 项");
      fireEvent.click(screen.getByTitle("打开 团队笔记"));
      await waitFor(() => expect(api.readKnowledge).toHaveBeenCalledWith("/vault/work/note.md"));
    });
    it.each([["enabled", true], ["not_installed", false]] as const)("groups people items under 名片知识库 only when people-kb is enabled (%s)", async (status, showsFolder) => {
      api.fetchPlugins.mockResolvedValue([{ name: "people-kb", label: "名片知识库", description: "", category: "preset", status, fields: [], current_values: {} }]);
      api.fetchKnowledge.mockResolvedValue([
        { source: "/vault/work/people/人物-张三.md", title: "人物 - 张三", tags: ["people", "张三"] },
        { source: "/vault/life/people/人物-李四.md", title: "人物 - 李四", tags: [] },
        { source: "/vault/work/coze/doc.md", title: "项目文档", tags: ["work/coze"] },
      ]);
      render(<Component />);
      await screen.findByText("人物 - 张三");
      expect(screen.getByText("人物 - 李四")).toBeInTheDocument();
      expect(screen.getByText("项目文档")).toBeInTheDocument();
      if (showsFolder) {
        expect(await screen.findByText("名片知识库")).toBeInTheDocument();
        expect(screen.queryByText("people")).toBeNull();
      } else {
        expect(await screen.findByText("people")).toBeInTheDocument();
        expect(screen.queryByText("名片知识库")).toBeNull();
      }
    });
  });
}
