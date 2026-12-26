"use client";

import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { Loader2, Plus, History, Trash2, Search, Book, Save, Pencil, X, ChevronRight, ChevronDown, Folder, FolderOpen, FileText, Copy, Check } from "lucide-react";
import { Button } from "@ethan/shared/ui/button";
import { Input } from "@ethan/shared/ui/input";
import { ScrollArea } from "@ethan/shared/ui/scroll-area";
import { WysiwygMarkdownEditor } from "@ethan/shared/components/wysiwyg-markdown-editor";
import { KnowledgeFolderGrid } from "@ethan/shared/components/knowledge-folder-grid";
import {
  KnowledgeItem,
  KnowledgeSearchMode,
  KnowledgeIndexStatus,
  fetchPlugins,
  readKnowledge,
  fetchKnowledge,
  addKnowledge,
  updateKnowledge,
  deleteKnowledge,
  searchKnowledgeWithStatus,
  previewKnowledgeImport,
  importKnowledgeHistory,
} from "@/lib/api";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { HistoryImportDialog } from "@ethan/shared/components/history-import-dialog";
import {
  buildKnowledgeTree,
  collectFolderPaths,
  countFolderItems,
  findKnowledgeFolder,
  groupSegments,
  type KnowledgeTreeNode,
} from "@ethan/shared/lib/knowledge-tree";

type PanelMode = "view" | "edit" | "add";

export function KnowledgeView() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const [items, setItems] = useState<KnowledgeItem[]>([]);
  const [selected, setSelected] = useState<KnowledgeItem | null>(null);
  const [panelMode, setPanelMode] = useState<PanelMode>("view");
  // 当前在卡片视图里打开的目录 path；null 表示未打开目录
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null);
  const deepLinkHandled = useRef(false);

  const [search, setSearch] = useState("");
  const [searchMode, setSearchMode] = useState<KnowledgeSearchMode>("hybrid");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [listError, setListError] = useState("");
  const [indexStatus, setIndexStatus] = useState<KnowledgeIndexStatus>();
  const [detailError, setDetailError] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const listRequest = useRef(0);
  const detailRequest = useRef(0);
  const [confirmState, setConfirmState] = useState<{ open: boolean; source: string }>({ open: false, source: "" });
  const [importOpen, setImportOpen] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [userToggled, setUserToggled] = useState(false); // 用户手动展开/折叠后不再自动全展开
  // 名片知识库插件启用时，把 people 条目收进独立分类（未启用则按原 tags 分组）
  const [peopleKbEnabled, setPeopleKbEnabled] = useState(false);

  const isSearching = search.trim().length > 0;
  const tree = useMemo(
    () => buildKnowledgeTree(items, { peopleKbEnabled }),
    [items, peopleKbEnabled],
  );
  const [autoExpandedFor, setAutoExpandedFor] = useState<KnowledgeTreeNode | null>(null);
  const itemCounts = useMemo(() => countFolderItems(tree), [tree]);
  const selectedFolderNode = useMemo(
    () => (selectedFolder === null ? undefined : findKnowledgeFolder(tree, selectedFolder)),
    [tree, selectedFolder],
  );

  // 数据变化时默认全部展开（用户手动操作过后不再覆盖）。
  // 用「渲染期按上一次快照调整 state」模式，避免 setState-in-effect 的级联渲染。
  if (!userToggled && !isSearching && tree !== autoExpandedFor) {
    const paths = new Set<string>();
    collectFolderPaths(tree, paths);
    setExpanded(paths);
    setAutoExpandedFor(tree);
  }

  useEffect(() => {
    let cancelled = false;
    fetchPlugins()
      .then((plugins) => {
        if (!cancelled) {
          const enabled = plugins.some((p) => p.name === "people-kb" && p.status === "enabled");
          setPeopleKbEnabled(enabled);
          // 分类切换后新的「名片知识库」目录需要重新参与默认展开，
          // 否则加载期间用户点过目录会留下旧展开态导致新分类折叠。
          if (enabled) setUserToggled(false);
        }
      })
      .catch(() => { if (!cancelled) setPeopleKbEnabled(false); });
    return () => { cancelled = true; };
  }, []);

  const toggleFolder = useCallback((path: string) => {
    setUserToggled(true);
    setExpanded(prev => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }, []);

  // Form fields (shared between add and edit)
  const [editTitle, setEditTitle] = useState("");
  const [editContent, setEditContent] = useState("");
  const [editTags, setEditTags] = useState("");

  const loadData = useCallback(async (q?: string, mode: KnowledgeSearchMode = "hybrid") => {
    const request = ++listRequest.current;
    setLoading(true);
    setListError("");
    try {
      const data = q ? await searchKnowledgeWithStatus(q, 10, mode) : { results: await fetchKnowledge() };
      if (request === listRequest.current) {
        setItems(data.results);
        setIndexStatus(data.index_status);
      }
    } catch (err) {
      if (request === listRequest.current) {
        setItems([]);
        setIndexStatus(undefined);
        setListError(err instanceof Error ? err.message : "加载知识失败");
      }
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, []);

  const handleSelect = useCallback(async (item: KnowledgeItem) => {
    const request = ++detailRequest.current;
    setSelected({ ...item, content: undefined });
    setSelectedFolder(null);
    setPanelMode("view");
    setDetailLoading(true);
    setDetailError("");
    setCopied(false);
    try {
      const detail = await readKnowledge(item.ref || item.source);
      if (request === detailRequest.current) setSelected({ ...item, ...detail });
    } catch (err) {
      if (request === detailRequest.current) {
        setDetailError(err instanceof Error ? err.message : "读取知识失败");
      }
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    const sourceParam = searchParams.get("source");
    if (!sourceParam || deepLinkHandled.current) return;
    void handleSelect({ source: sourceParam, title: sourceParam });
    deepLinkHandled.current = true;
    router.replace("/knowledge", { scroll: false });
  }, [searchParams, router, handleSelect]);

  useEffect(() => {
    const timer = setTimeout(() => {
      loadData(search.trim() || undefined, searchMode);
    }, 300);
    return () => clearTimeout(timer);
  }, [search, searchMode, loadData]);

  function handleNewClick() {
    ++detailRequest.current;
    setDetailLoading(false);
    setDetailError("");
    setSelected(null);
    setSelectedFolder(null);
    setEditTitle("");
    setEditContent("");
    setEditTags("");
    setPanelMode("add");
  }

  function handleEditClick() {
    if (!selected || detailLoading || detailError) return;
    setEditTitle(selected.title);
    setEditContent(selected.content ?? "");
    setEditTags(selected.tags?.join(", ") ?? "");
    setPanelMode("edit");
  }

  function handleCancelEdit() {
    setPanelMode("view");
  }

  const handleSave = async () => {
    if (panelMode === "add") {
      if (!editTitle.trim() || !editContent.trim()) return;
      setSaving(true);
      try {
        const tags = editTags.split(",").map(t => t.trim()).filter(Boolean);
        await addKnowledge({ title: editTitle, content: editContent, tags });
        await loadData(search.trim() || undefined, searchMode);
        setPanelMode("view");
        setSelected(null);
      } catch (err) {
        console.error("Failed to add", err);
        alert("Failed to add item");
      } finally {
        setSaving(false);
      }
    } else if (panelMode === "edit" && selected) {
      if (!editTitle.trim() || !editContent.trim()) return;
      setSaving(true);
      try {
        const tags = editTags.split(",").map(t => t.trim()).filter(Boolean);
        await updateKnowledge(selected.source, { title: editTitle, content: editContent, tags });
        const updated: KnowledgeItem = { ...selected, title: editTitle, content: editContent, tags };
        await loadData(search.trim() || undefined, searchMode);
        setSelected(updated);
        setPanelMode("view");
      } catch (err) {
        console.error("Failed to update", err);
        alert("Failed to update item");
      } finally {
        setSaving(false);
      }
    }
  };

  const handleDelete = (source: string) => {
    setConfirmState({ open: true, source });
  };

  const doDelete = async () => {
    const source = confirmState.source;
    setConfirmState({ open: false, source: "" });
    try {
      await deleteKnowledge(source);
      setItems(prev => prev.filter(i => i.source !== source));
      if (selected?.source === source) {
        ++detailRequest.current;
        setDetailLoading(false);
        setDetailError("");
        setSelected(null);
        setPanelMode("view");
      }
    } catch (err) {
      console.error("Failed to delete", err);
      alert("Failed to delete item");
    }
  };

  const isFormMode = panelMode === "add" || panelMode === "edit";
  const openFolder = (path: string) => {
    setSelectedFolder(path);
    setSelected(null);
    ++detailRequest.current;
    setDetailLoading(false);
    setDetailError("");
    setPanelMode("view");
    setUserToggled(true);
    setExpanded(prev => new Set(prev).add(path));
  };
  const goBackFolder = () => {
    if (!selectedFolder) return;
    const parent = selectedFolder.split("/").slice(0, -1).join("/");
    setSelectedFolder(parent);
    setSelected(null);
  };

  return (
    <div className="flex h-full w-full bg-background border-l border-border/40">
      <ConfirmDialog
        open={confirmState.open}
        title="删除知识条目"
        description="确定要删除这条知识吗？此操作无法撤销。"
        confirmLabel="删除"
        onConfirm={doDelete}
        onCancel={() => setConfirmState({ open: false, source: "" })}
      />
      <HistoryImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onPreview={previewKnowledgeImport}
        onImport={importKnowledgeHistory}
        onImported={() => loadData(search.trim() || undefined, searchMode)}
      />

      {/* Sidebar */}
      <div className="w-64 border-r border-border/40 flex flex-col bg-muted/10 shrink-0">
        <div className="p-3 border-b border-border/40 flex items-center justify-between">
          <h2 className="font-semibold flex items-center gap-2 text-sm">
            <Book className="w-4 h-4" />
            知识库
          </h2>
          <div className="flex items-center gap-0.5">
            <Button variant="ghost" size="icon" onClick={() => setImportOpen(true)} title="导入历史对话">
              <History className="w-4 h-4" />
            </Button>
            <Button variant="ghost" size="icon" onClick={handleNewClick} title="添加知识">
              <Plus className="w-4 h-4" />
            </Button>
          </div>
        </div>

        {/* Search */}
        <div className="p-2 border-b border-border/40 space-y-2">
          <div className="relative">
            <Search className="absolute left-2.5 top-2 h-3.5 w-3.5 text-muted-foreground" />
            <Input
              placeholder="搜索..."
              value={search}
              onChange={e => {
                ++listRequest.current;
                setSearch(e.target.value);
              }}
              onKeyDown={e => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing && !loading && isSearching) {
                  void loadData(search.trim(), searchMode);
                }
              }}
              className="pl-8 h-8 text-xs"
            />
          </div>
          <Button
            variant={searchMode === "hybrid" ? "default" : "outline"}
            size="sm"
            onClick={() => {
              ++listRequest.current;
              setSearchMode(m => m === "keyword" ? "hybrid" : "keyword");
            }}
            className={
              "w-full h-auto rounded px-2 py-1 text-[11px] font-medium transition-colors " +
              (searchMode === "hybrid"
                ? "border-primary bg-primary text-primary-foreground hover:bg-primary/90"
                : "border-input bg-background text-muted-foreground hover:border-foreground/40 hover:bg-background hover:text-foreground")
            }
          >
            {searchMode === "hybrid" ? "混合检索" : "关键词检索"}
          </Button>
          {isSearching && (
            <Button variant="outline" size="sm" className="w-full h-7 text-xs" disabled={loading}
              onClick={() => void loadData(search.trim(), searchMode)}>
              再次搜索
            </Button>
          )}
        </div>

        {isSearching && indexStatus && indexStatus.state !== "ready" && !listError && (
          <div role={indexStatus.state === "failed" ? "alert" : "status"}
            className={`px-3 py-2 text-xs break-words border-b border-border/40 ${indexStatus.state === "failed" ? "text-destructive" : "text-muted-foreground"}`}>
            {indexStatus.state === "failed"
              ? `知识索引同步失败${indexStatus.error ? `：${indexStatus.error}` : ""}。`
              : indexStatus.state === "building" ? "知识索引首次构建中。" : "知识索引同步中。"}
            {indexStatus.may_be_stale && "搜索结果可能不是最新。"}
            稍后可点击“再次搜索”查看最新结果。
          </div>
        )}

        <ScrollArea className="flex-1">
          <div className="p-2 space-y-0.5">
            {listError ? (
              <div role="alert" className="p-4 text-xs text-destructive break-words">{listError}</div>
            ) : loading ? (
              <div className="flex justify-center py-6">
                <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
              </div>
            ) : items.length === 0 ? (
              <div className="p-4 text-xs text-muted-foreground text-center">
                {isSearching && indexStatus && indexStatus.state !== "ready"
                  ? indexStatus.state === "failed" ? "索引同步失败，暂无法确认匹配结果" : "索引尚未同步完成，请稍后再次搜索"
                  : isSearching ? "无匹配结果" : "暂无知识条目"}
              </div>
            ) : isSearching ? (
              // 搜索态：平铺结果（跨目录），带所属目录路径提示
              items.map(item => {
                const segs = groupSegments(item, peopleKbEnabled);
                return (
                  <Button
                    key={item.source}
                    variant="ghost"
                    onClick={() => handleSelect(item)}
                    className={`w-full h-auto items-start justify-start gap-2 whitespace-normal rounded-md px-2 py-1.5 text-left text-sm font-normal transition-colors ${
                      selected?.source === item.source && panelMode !== "add"
                        ? "bg-primary/10 text-primary hover:bg-primary/10 hover:text-primary"
                        : "text-foreground hover:bg-muted hover:text-foreground"
                    }`}
                  >
                    <FileText className="w-3.5 h-3.5 mt-0.5 shrink-0 text-muted-foreground" />
                    <span className="min-w-0">
                      <span className="block text-sm truncate">{item.title}</span>
                      {item.content && (
                        <span className="block text-xs text-muted-foreground line-clamp-3 whitespace-pre-wrap break-words">{item.content}</span>
                      )}
                      {segs.length > 0 && (
                        <span className="block text-[10px] text-muted-foreground truncate">{segs.join(" / ")}</span>
                      )}
                    </span>
                  </Button>
                );
              })
            ) : (
              <TreeView
                node={tree}
                depth={0}
                expanded={expanded}
                onToggle={toggleFolder}
                selectedFolder={selectedFolder}
                onSelectFolder={openFolder}
                selectedSource={panelMode === "add" ? null : (selected?.source ?? null)}
                onSelect={handleSelect}
                itemCounts={itemCounts}
              />
            )}
          </div>
        </ScrollArea>
      </div>

      {/* Main panel */}
      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        {/* Header */}
        <div className="p-4 border-b border-border/40 flex items-center justify-between bg-card shrink-0">
          <h2 className="font-semibold truncate flex-1 pr-4">
            {panelMode === "add"
              ? "添加知识"
              : panelMode === "edit"
              ? `编辑：${selected?.title}`
              : (selected?.title ?? selectedFolderNode?.name ?? "")}
          </h2>
          <div className="flex items-center gap-2 shrink-0">
            {isFormMode ? (
              <>
                <Button variant="ghost" size="sm" onClick={handleCancelEdit} className="gap-1.5">
                  <X className="h-4 w-4" />
                  取消
                </Button>
                <Button
                  size="sm"
                  onClick={handleSave}
                  disabled={saving || !editTitle.trim() || !editContent.trim()}
                  className="gap-1.5"
                >
                  {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                  保存
                </Button>
              </>
            ) : selected ? (
              <>
                <Button variant="ghost" size="sm" onClick={handleEditClick} disabled={detailLoading || !!detailError} className="gap-1.5">
                  <Pencil className="h-4 w-4" />
                  编辑
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-muted-foreground hover:text-destructive gap-1.5"
                  disabled={detailLoading || !!detailError}
                  onClick={() => handleDelete(selected.source)}
                >
                  <Trash2 className="h-4 w-4" />
                  删除
                </Button>
              </>
            ) : null}
          </div>
        </div>

        {/* Body */}
        {isFormMode ? (
          <ScrollArea className="flex-1 p-6">
            <div className="max-w-3xl mx-auto space-y-4 pb-20">
              <div className="grid gap-2">
                <label className="text-sm font-medium">标题</label>
                <Input
                  placeholder="Title"
                  value={editTitle}
                  onChange={e => setEditTitle(e.target.value)}
                />
              </div>
              <div className="grid gap-2">
                <label className="text-sm font-medium">标签（逗号分隔）</label>
                <Input
                  placeholder="tag1, tag2, tag3"
                  value={editTags}
                  onChange={e => setEditTags(e.target.value)}
                />
              </div>
              <div className="grid gap-2">
                <div className="flex items-center justify-between">
                  <label className="text-sm font-medium">内容</label>
                  <span className="text-xs text-muted-foreground">{editContent.length} 字符</span>
                </div>
                <WysiwygMarkdownEditor
                  value={editContent}
                  onChange={setEditContent}
                  placeholder="支持 Markdown 格式..."
                  ariaLabel="编辑知识内容"
                  minHeight={320}
                />
              </div>
            </div>
          </ScrollArea>
        ) : selected ? (
          <ScrollArea className="flex-1 p-6">
            <div className="max-w-3xl mx-auto pb-20 space-y-4">
              <div className="text-xs text-muted-foreground break-all">来源：{selected.source}</div>
              {selected.ref && (
                <div className="flex items-start gap-2 text-xs text-muted-foreground">
                  <span className="break-all select-all">引用：{selected.ref}</span>
                  <Button variant="ghost" size="sm" className="shrink-0 gap-1" onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(selected.ref!);
                      setCopied(true);
                    } catch {
                      alert("复制失败，请手动选择引用复制");
                    }
                  }}>
                    {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    {copied ? "已复制" : "复制引用"}
                  </Button>
                </div>
              )}
              {detailLoading && <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />读取完整正文...</div>}
              {detailError && (
                <div role="alert" className="text-sm text-destructive">
                  {detailError}
                  <Button variant="ghost" size="sm" onClick={() => handleSelect(selected)}>重试</Button>
                </div>
              )}
              {selected.tags && selected.tags.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {selected.tags.map(tag => (
                    <span key={tag} className="text-xs bg-secondary text-secondary-foreground px-2 py-0.5 rounded-full">
                      {tag}
                    </span>
                  ))}
                </div>
              )}
              {!detailLoading && !detailError && selected.content && (
                <WysiwygMarkdownEditor
                  value={selected.content}
                  onChange={() => {}}
                  ariaLabel="知识正文"
                  disabled
                  minHeight={240}
                />
              )}
            </div>
          </ScrollArea>
        ) : selectedFolderNode ? (
          <ScrollArea className="flex-1 p-6">
            <KnowledgeFolderGrid
              node={selectedFolderNode}
              folderName={selectedFolderNode.name || "知识库"}
              onBack={selectedFolder ? goBackFolder : undefined}
              onOpenFolder={(child) => openFolder(child.path)}
              onOpenItem={handleSelect}
            />
          </ScrollArea>
        ) : (
          <div className="flex-1 flex items-center justify-center text-muted-foreground text-sm">
            选择一条知识查看详情，或点击 <Plus className="h-3.5 w-3.5 mx-1" /> 添加新内容
          </div>
        )}
      </div>
    </div>
  );
}

// ── 目录树渲染 ──────────────────────────────────────────────────────
function TreeView({
  node,
  depth,
  expanded,
  onToggle,
  selectedFolder,
  onSelectFolder,
  selectedSource,
  onSelect,
  itemCounts,
}: {
  node: KnowledgeTreeNode;
  depth: number;
  expanded: Set<string>;
  onToggle: (path: string) => void;
  selectedFolder: string | null;
  onSelectFolder: (path: string) => void;
  selectedSource: string | null;
  onSelect: (item: KnowledgeItem) => void;
  itemCounts: Map<string, number>;
}) {
  // 子目录名排序，条目按标题排序
  const folders = Array.from(node.children.values()).sort((a, b) => a.name.localeCompare(b.name));
  const items = [...node.items].sort((a, b) => a.title.localeCompare(b.title));

  return (
    <>
      {folders.map(child => {
        const isOpen = expanded.has(child.path);
        const count = itemCounts.get(child.path) ?? 0;
        return (
          <div key={child.path}>
            <div
              className={`flex items-center rounded-md transition-colors ${selectedFolder === child.path ? "bg-primary/10 text-primary" : "hover:bg-muted"}`}
              style={{ paddingLeft: `${depth * 12 + 2}px` }}
            >
              <Button
                variant="ghost"
                size="icon-xs"
                onClick={() => onToggle(child.path)}
                className="size-auto h-6 w-5 shrink-0 rounded p-0 text-muted-foreground hover:bg-transparent hover:text-foreground"
                aria-label={isOpen ? `折叠 ${child.name}` : `展开 ${child.name}`}
                aria-expanded={isOpen}
              >
                {isOpen ? <ChevronDown className="w-3.5 h-3.5" />
                        : <ChevronRight className="w-3.5 h-3.5" />}
              </Button>
              <Button
                variant="ghost"
                onClick={() => onSelectFolder(child.path)}
                className="h-auto min-w-0 flex-1 items-center justify-start gap-1 rounded-md px-1 py-1 text-left text-sm font-normal text-foreground hover:bg-transparent"
              >
                {isOpen ? <FolderOpen className="w-3.5 h-3.5 shrink-0 text-primary/70" />
                        : <Folder className="w-3.5 h-3.5 shrink-0 text-primary/70" />}
                <span className="truncate font-medium">{child.name}</span>
                <span className="ml-auto pl-1 text-[10px] text-muted-foreground shrink-0">{count}</span>
              </Button>
            </div>
            {isOpen && (
              <TreeView
                node={child}
                depth={depth + 1}
                expanded={expanded}
                onToggle={onToggle}
                selectedFolder={selectedFolder}
                onSelectFolder={onSelectFolder}
                selectedSource={selectedSource}
                onSelect={onSelect}
                itemCounts={itemCounts}
              />
            )}
          </div>
        );
      })}
      {items.map(item => (
        <Button
          key={item.source}
          variant="ghost"
          onClick={() => onSelect(item)}
          className={`w-full h-auto justify-start gap-1.5 rounded-md px-1.5 py-1 text-left text-sm font-normal transition-colors ${
            selectedSource === item.source ? "bg-primary/10 text-primary hover:bg-primary/10 hover:text-primary" : "text-foreground hover:bg-muted hover:text-foreground"
          }`}
          style={{ paddingLeft: `${depth * 12 + 8}px` }}
        >
          <FileText className="w-3.5 h-3.5 shrink-0 text-muted-foreground" />
          <span className="truncate text-sm">{item.title}</span>
        </Button>
      ))}
    </>
  );
}
