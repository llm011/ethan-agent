"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { markdownRemarkPlugins } from "@ethan/shared/lib/markdown";
import {
  DailySummary,
  StructuredMemory,
  StructuredMemoryType,
  fetchDailySummariesPage,
  fetchPlugins,
  fetchStructuredMemoriesPage,
  forgetStructuredMemory,
  triggerStructuredConsolidation,
  updateStructuredMemory,
  wakeStructuredMemory,
} from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader } from "@ethan/shared/ui/card";
import { ScrollArea } from "@ethan/shared/ui/scroll-area";
import { Button } from "@ethan/shared/ui/button";
import { HeaderFillet } from "@/components/header-fillet";
import { Badge } from "@ethan/shared/ui/badge";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { WysiwygMarkdownEditor } from "@ethan/shared/components/wysiwyg-markdown-editor";
import {
  MEMORY_PAGE_SIZE,
  hasMoreAfter,
  mergePage,
  type LoadedList,
} from "@ethan/shared/lib/memory-paging";
import {
  scrollContainerToTop,
  useDoubleTapTab,
  useLoadMoreOnReachEnd,
} from "@ethan/shared/lib/use-memory-list";
import { Archive, Calendar, Check, Loader2, Pencil, RefreshCw, RotateCcw, Trash2, X, Zap } from "lucide-react";
import { Input } from "@ethan/shared/ui/input";

const CJK = /[一-鿿㐀-䶿　-〿＀-￯⺀-⻿]/;
function fixBold(text: string): string {
  let fixed = text.replace(/\*\*\s+([^\*]+?)\s+\*\*/g, "**$1**");
  fixed = fixed
    .replace(/([^\s*_\\`])\*\*/g, (match, c) => (CJK.test(c) ? `${c}​**` : `${c} **`))
    .replace(/\*\*([^\s*_\\`])/g, (match, c) => (CJK.test(c) ? `**​${c}` : `** ${c}`));
  return fixed;
}

const markdownComponents = {
  pre: ({ children }: any) => (
    <pre className="bg-background/50 rounded-lg p-3 overflow-x-auto text-xs">{children}</pre>
  ),
  code: ({ className, children, ...props }: any) => {
    const isInline = !className;
    return isInline ? (
      <code className="bg-background/50 px-1 py-0.5 rounded text-xs" {...props}>{children}</code>
    ) : (
      <code className={className} {...props}>{children}</code>
    );
  },
};

interface InlineEditorProps {
  initialValue: string;
  onSave: (value: string) => Promise<void>;
  onCancel: () => void;
}

function InlineEditor({ initialValue, onSave, onCancel }: InlineEditorProps) {
  const [draft, setDraft] = useState(initialValue);
  const [saving, setSaving] = useState(false);

  const handleSave = async () => {
    setSaving(true);
    try {
      await onSave(draft);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-3 rounded-xl border border-primary/40 p-2 bg-muted/10">
      <WysiwygMarkdownEditor
        value={draft}
        onChange={setDraft}
        placeholder="输入 Markdown 内容..."
        ariaLabel="编辑记忆内容"
        minHeight={180}
      />
      <div className="flex gap-2 justify-end p-2 pt-3">
        <Button size="sm" variant="ghost" onClick={onCancel} disabled={saving}>
          <X className="h-3.5 w-3.5 mr-1" /> 取消
        </Button>
        <Button size="sm" onClick={handleSave} disabled={saving || !draft.trim()}>
          {saving ? <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> : <Check className="h-3.5 w-3.5 mr-1" />}
          保存
        </Button>
      </div>
    </div>
  );
}

type Tab = "personal" | "preference" | "methodology" | "activity" | "decisions" | "companion" | "daily";

interface TabConfig {
  key: Tab;
  label: string;
  types?: StructuredMemoryType[];
  domain?: "general" | "companion";
  empty: string;
}

const TABS: TabConfig[] = [
  { key: "personal", label: "个人信息", types: ["personal_information"], domain: "general", empty: "暂无个人信息" },
  { key: "preference", label: "偏好", types: ["preference"], domain: "general", empty: "暂无偏好" },
  { key: "methodology", label: "方法论", types: ["methodology"], domain: "general", empty: "暂无方法论" },
  { key: "activity", label: "正在做的事", types: ["activity"], domain: "general", empty: "暂无活动或目标" },
  { key: "decisions", label: "决定与约定", types: ["decision", "relationship"], domain: "general", empty: "暂无决定或约定" },
  { key: "companion", label: "陪伴倾听", types: ["companion"], domain: "companion", empty: "暂无陪伴倾听记忆" },
  { key: "daily", label: "每日摘要", empty: "暂无每日摘要" },
];

function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    candidate: "候选",
    active: "生效",
    disputed: "冲突",
    superseded: "已替代",
    expired: "已过期",
    forgotten: "已遗忘",
    dormant: "已归档",
  };
  return labels[status] || status;
}

function MemoryCard({
  memory,
  editing,
  onEdit,
  onSave,
  onDelete,
  onWake,
}: {
  memory: StructuredMemory;
  editing: boolean;
  onEdit: () => void;
  onSave: (content: string) => Promise<void>;
  onDelete: () => void;
  onWake?: () => void;
}) {
  const dormant = memory.status === "dormant";
  return (
    <Card className="shadow-none border-border/60 bg-muted/10">
      <CardHeader className="pb-2">
        <div className="flex justify-between items-start gap-3">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <Badge variant={memory.status === "active" ? "default" : "secondary"}>{statusLabel(memory.status)}</Badge>
            <Badge variant="outline">{memory.dimension}</Badge>
            <span className="text-[11px] text-muted-foreground">
              {memory.scope_type}:{memory.scope_id}
            </span>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {dormant ? (
              onWake && (
                <Button variant="ghost" size="icon" className="h-7 w-7" onClick={onWake} aria-label="唤醒记忆">
                  <RotateCcw className="h-3.5 w-3.5" />
                </Button>
              )
            ) : (
              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={onEdit} aria-label="编辑记忆">
                <Pencil className="h-3.5 w-3.5" />
              </Button>
            )}
            <Button variant="ghost" size="icon" className="h-7 w-7 hover:text-destructive" onClick={onDelete} aria-label="遗忘记忆">
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
        <CardDescription className="text-[11px]">
          {new Date(memory.updated_at * 1000).toLocaleString()} · {Math.round(memory.confidence * 100)}% 置信度
          {memory.source_session_id ? ` · 来源 ${memory.source_session_id}` : ""}
          {dormant && memory.dormant_at ? ` · 归档于 ${new Date(memory.dormant_at * 1000).toLocaleDateString()}` : ""}
        </CardDescription>
      </CardHeader>
      <CardContent className="pt-0">
        {editing ? (
          <InlineEditor initialValue={memory.content} onSave={onSave} onCancel={onEdit} />
        ) : (
          <div className="prose prose-sm dark:prose-invert max-w-none">
            <ReactMarkdown remarkPlugins={markdownRemarkPlugins()} components={markdownComponents}>
              {fixBold(memory.content || "*Empty*")}
            </ReactMarkdown>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function DailySummaryCard({ summary }: { summary: DailySummary }) {
  return (
    <Card className="shadow-none border-border/60 bg-muted/10">
      <CardHeader className="pb-2">
        <div className="flex items-center gap-2">
          <Badge variant={summary.memory_domain === "companion" ? "secondary" : "default"}>
            {summary.memory_domain === "companion" ? "陪伴倾听" : "普通"}
          </Badge>
          <span className="text-sm font-medium">{summary.local_date}</span>
        </div>
        <CardDescription className="text-[11px]">pipeline {summary.pipeline_version}</CardDescription>
      </CardHeader>
      <CardContent className="pt-0">
        <div className="prose prose-sm dark:prose-invert max-w-none">
          <ReactMarkdown remarkPlugins={markdownRemarkPlugins()} components={markdownComponents}>
            {fixBold(summary.summary_text || "*Empty*")}
          </ReactMarkdown>
        </div>
      </CardContent>
    </Card>
  );
}

export function MemoryView() {
  const [activeTab, setActiveTab] = useState<Tab>("personal");
  // 陪伴倾听插件（companion-listen）未启用时，不展示对应的记忆入口
  const [companionEnabled, setCompanionEnabled] = useState(false);
  // 列表和它已覆盖的偏移**绑在一起**：分页错位几乎都出在「两者不同步」——
  // 刷新把列表换回第一页、去重后列表长得比水位慢。合成一个 state 就没法各改各的。
  const [memoryList, setMemoryList] = useState<LoadedList<StructuredMemory>>({ items: [], offset: 0 });
  const [summaryList, setSummaryList] = useState<LoadedList<DailySummary>>({ items: [], offset: 0 });
  const memories = memoryList.items;
  const summaries = summaryList.items;
  const [dateFilter, setDateFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [consolidating, setConsolidating] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [showDormant, setShowDormant] = useState(false);
  const [error, setError] = useState("");
  const [confirmState, setConfirmState] = useState<{
    open: boolean;
    description: string;
    onConfirm: () => void;
  }>({ open: false, description: "", onConfirm: () => {} });
  const [notice, setNotice] = useState<{ type: "success" | "error"; text: string } | null>(null);
  // 分页：hasMore 由后端 total 推；loadingMore 防重入（滚到底会连续触发）
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const viewportRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 3000);
    return () => clearTimeout(t);
  }, [notice]);

  useEffect(() => {
    let cancelled = false;
    fetchPlugins()
      .then((plugins) => {
        if (!cancelled) {
          setCompanionEnabled(plugins.some((p) => p.name === "companion-listen" && p.status === "enabled"));
        }
      })
      .catch(() => { if (!cancelled) setCompanionEnabled(false); });
    return () => { cancelled = true; };
  }, []);

  const visibleTabs = useMemo(
    () => TABS.filter((tab) => tab.key !== "companion" || companionEnabled),
    [companionEnabled],
  );

  useEffect(() => {
    if (!companionEnabled) {
      setActiveTab((prev) => (prev === "companion" ? "personal" : prev));
    }
  }, [companionEnabled]);

  const activeConfig = useMemo(
    () => visibleTabs.find(tab => tab.key === activeTab) || visibleTabs[0] || TABS[0],
    [activeTab, visibleTabs],
  );

  // 按日期查摘要时不分页（一天通常 1-2 条）；只有「全部日期」才翻页
  const dailyPaged = activeTab === "daily" && !dateFilter;

  // 当前列表对应的是哪个查询。换 tab / 改日期 / 切归档视图 = 换查询，新列表和旧的
  // 没有关系，必须整体重建；同一个查询下的刷新（编辑/删除/唤醒/沉淀）才保留已翻出来的页。
  const queryKey = `${activeTab}|${dateFilter}|${showDormant}`;
  const loadedQueryRef = useRef<string | null>(null);

  const loadData = useCallback(async (offset = 0) => {
    if (offset === 0) setLoading(true);
    setEditingId(null);
    setError("");
    const sameQuery = loadedQueryRef.current === queryKey;
    loadedQueryRef.current = queryKey;
    try {
      if (activeTab === "daily") {
        const limit = dailyPaged ? MEMORY_PAGE_SIZE : 90;
        const page = await fetchDailySummariesPage({
          date: dateFilter || undefined,
          limit,
          offset,
        });
        setSummaryList(prev => mergePage(prev.items, page.items, offset, sameQuery, limit));
        // 按日期查时后端忽略 offset（一天 1-2 条），这时候不能承诺「还有更多」，
        // 否则滚到底会反复拉同一份
        setHasMore(dailyPaged && hasMoreAfter(page.items, page.total ?? undefined, offset));
        setMemoryList({ items: [], offset: 0 });
        return;
      }
      // 多 type 一次请求（逗号分隔），一个 offset —— 各 type 各分页会错乱
      const types = activeConfig.types || [];
      const page = await fetchStructuredMemoriesPage({
        type: types.length === 1 ? types[0] : types,
        status: showDormant ? "dormant" : "active",
        domain: activeConfig.domain || "general",
        limit: MEMORY_PAGE_SIZE,
        offset,
      });
      const sorted = [...page.items].sort(
        (a, b) => b.importance - a.importance || b.updated_at - a.updated_at,
      );
      // 追加分页时不能重排整体（会把已翻出来的页顺序打乱），mergePage 只在尾部并入
      setMemoryList(prev => mergePage(prev.items, sorted, offset, sameQuery));
      setHasMore(hasMoreAfter(page.items, page.total, offset));
      setSummaryList({ items: [], offset: 0 });
    } catch (err) {
      console.error(err);
      setError("加载记忆失败，请稍后重试");
    } finally {
      setLoading(false);
      setLoadingMore(false);
    }
  }, [activeConfig, activeTab, dateFilter, showDormant, dailyPaged, queryKey]);

  // 依赖 `loadData` 即隐含依赖 `activeConfig`：它只在 activeTab 变化时才换引用，
  // 等价于「切 tab 就整份重拉」。这是刻意的 —— 哪天把 TABS 改成动态生成（每次渲染新建
  // 数组）会让 useMemo 失效，那时必须先改这里，否则会变成请求风暴。
  useEffect(() => {
    loadData(0);
  }, [loadData]);

  /** 滚到底加载下一页。offset 用「已覆盖的偏移水位」，不是当前列表长度。 */
  const loadMore = useCallback(() => {
    if (loadingMore || loading || !hasMore) return;
    setLoadingMore(true);
    loadData(activeTab === "daily" ? summaryList.offset : memoryList.offset);
  }, [activeTab, summaryList.offset, memoryList.offset, hasMore, loading, loadingMore, loadData]);

  // 哨兵进入视野 → 拉下一页。observer 的拆卸与回调防抖都在共享 hook 里，两端只此一份。
  const sentinelRef = useLoadMoreOnReachEnd(hasMore, loading || loadingMore, loadMore);

  const scrollToTop = useCallback(() => scrollContainerToTop(viewportRef.current), []);

  // 单击切 tab（延迟 ~300ms 生效）、双击「切到该 tab + 回到顶部」
  const handleTabClick = useDoubleTapTab<Tab>(
    useCallback((key: Tab) => setActiveTab(key), []),
    useCallback((key: Tab) => {
      setActiveTab(key);
      scrollToTop();
    }, [scrollToTop]),
  );

  const handleSave = async (memory: StructuredMemory, content: string) => {
    await updateStructuredMemory(memory.id, { content });
    setEditingId(null);
    await loadData();
  };

  const handleDelete = (memory: StructuredMemory) => {
    setConfirmState({
      open: true,
      description: memory.status === "dormant"
        ? "这条记忆已归档（不再参与召回）。确认彻底遗忘？内容和来源引用将被清除，操作不可撤销。"
        : "确认遗忘这条结构化记忆？内容和来源引用将被清除，操作不可撤销。",
      onConfirm: async () => {
        setConfirmState(prev => ({ ...prev, open: false }));
        await forgetStructuredMemory(memory.id);
        await loadData();
      },
    });
  };

  const handleWake = async (memory: StructuredMemory) => {
    try {
      await wakeStructuredMemory(memory.id);
      setNotice({ type: "success", text: "记忆已唤醒，重新参与召回" });
      await loadData();
    } catch (err) {
      console.error(err);
      setNotice({ type: "error", text: "唤醒记忆失败" });
    }
  };

  const handleConsolidate = async () => {
    setConsolidating(true);
    try {
      const result = await triggerStructuredConsolidation(dateFilter || undefined);
      const data = result.result;
      setNotice({ type: "success", text: `结构化沉淀完成：${String(data.candidates ?? 0)} 个候选，${String(data.admitted ?? 0)} 条生效记忆` });
      await loadData();
    } catch (err) {
      console.error(err);
      setNotice({ type: "error", text: "结构化沉淀失败" });
    } finally {
      setConsolidating(false);
    }
  };

  return (
    <div className="flex flex-col h-full bg-background text-foreground">
      <ConfirmDialog
        open={confirmState.open}
        description={confirmState.description}
        destructive
        onConfirm={confirmState.onConfirm}
        onCancel={() => setConfirmState(prev => ({ ...prev, open: false }))}
      />

      <header className="relative h-12 border-b border-border bg-sidebar flex items-center px-4 gap-3 shrink-0">
        <HeaderFillet />
        <div className="flex-1 overflow-x-auto">
          <div className="inline-flex items-center gap-0.5 rounded-lg bg-muted/60 p-1 min-w-max">
            {visibleTabs.map(tab => (
              <button
                key={tab.key}
                className={`rounded-md px-3 py-1 text-sm font-medium transition-colors whitespace-nowrap ${
                  activeTab === tab.key
                    ? "bg-background text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground"
                }`}
                onClick={() => handleTabClick(tab.key)}
                title="双击回到顶部"
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>
        <Button
          variant={showDormant ? "default" : "ghost"}
          size="sm"
          onClick={() => setShowDormant(prev => !prev)}
          disabled={activeTab === "daily"}
          aria-label="切换归档视图"
        >
          <Archive className="h-3.5 w-3.5 mr-1" />
          归档
        </Button>
        <Button variant="ghost" size="icon" onClick={() => loadData()} disabled={loading} aria-label="刷新记忆">
          {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
        </Button>
      </header>

      <ScrollArea className="flex-1" viewportRef={viewportRef}>
        <div className="p-4 pb-6 max-w-5xl mx-auto w-full space-y-3">
          {activeTab === "daily" && (
            <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
              <div className="flex items-center gap-2">
                <Calendar className="h-4 w-4 text-muted-foreground" />
                <Input
                  type="date"
                  className="text-sm px-2 py-1 border border-border rounded bg-background h-auto"
                  value={dateFilter}
                  onChange={event => setDateFilter(event.target.value)}
                />
                {dateFilter && <Button variant="ghost" size="sm" onClick={() => setDateFilter("")}>清除</Button>}
              </div>
              <Button variant="outline" size="sm" onClick={handleConsolidate} disabled={consolidating}>
                {consolidating ? <Loader2 className="h-3.5 w-3.5 mr-1 animate-spin" /> : <Zap className="h-3.5 w-3.5 mr-1" />}
                结构化沉淀
              </Button>
            </div>
          )}

          {loading && memories.length === 0 && summaries.length === 0 && (
            <div className="flex justify-center py-12">
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            </div>
          )}
          {notice && (
            <div className={`text-center text-sm py-2 rounded-md ${notice.type === "success" ? "bg-green-500/10 text-green-600" : "bg-destructive/10 text-destructive"}`}>
              {notice.text}
            </div>
          )}
          {error && <div className="text-center text-destructive py-8 text-sm">{error}</div>}
          {!loading && !error && activeTab !== "daily" && memories.length === 0 && (
            <div className="text-center text-muted-foreground py-12 text-sm">
              {showDormant ? "暂无归档记忆" : activeConfig.empty}
              <p className="mt-2 text-xs">结构化记忆会在每 5 轮对话和每日沉淀时更新</p>
            </div>
          )}
          {!loading && !error && activeTab === "daily" && summaries.length === 0 && (
            <div className="text-center text-muted-foreground py-12 text-sm">
              {activeConfig.empty}
              <p className="mt-2 text-xs">每日按普通与陪伴倾听两个 domain 独立压缩</p>
            </div>
          )}

          {activeTab !== "daily" && memories.map(memory => (
            <MemoryCard
              key={memory.id}
              memory={memory}
              editing={editingId === memory.id}
              onEdit={() => setEditingId(editingId === memory.id ? null : memory.id)}
              onSave={content => handleSave(memory, content)}
              onDelete={() => handleDelete(memory)}
              onWake={() => handleWake(memory)}
            />
          ))}
          {activeTab === "daily" && summaries.map(summary => <DailySummaryCard key={summary.id} summary={summary} />)}

          {/* 分页哨兵：进入视野就拉下一页；hasMore 时显示转圈 */}
          <div ref={sentinelRef} className="h-px" aria-hidden />
          {hasMore && (
            <div className="flex justify-center py-4">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          )}
        </div>
      </ScrollArea>
    </div>
  );
}
