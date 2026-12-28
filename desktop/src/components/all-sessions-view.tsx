import { useEffect, useState, useCallback } from "react";
import { useLocation } from "react-router-dom";
import { format } from "date-fns";
import { zhCN } from "date-fns/locale";
import { SessionInfo, fetchSessions, isScheduledSession, scheduledSessionTitle, fetchSession, renameSession, deleteSession, deleteSessionsBatch, toggleDoneSessionsBatch, cleanupTrivialSessions, fetchModes, pinSession, unpinSession, listArchives, fetchArchiveSessions, fetchArchiveSession, searchAllSessions, fetchArchiveMessageIntermediate, fetchArchiveToolRaw, type ModeEntry, type ArchiveEntry } from "@/lib/api";
import { hasUnread } from "@ethan/shared/lib/unread";
import { UnreadDot } from "@ethan/shared/components/unread-dot";
import { Loader2, Search, Calendar, MessageSquare, ChevronLeft, ChevronRight, Pencil, Trash2, Check, X, Eraser, Pin, PinOff, CircleCheck, ListChecks } from "lucide-react";
import { Button } from "@ethan/shared/ui/button";
import { Badge } from "@ethan/shared/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@ethan/shared/ui/select";
import { Checkbox } from "@ethan/shared/ui/checkbox";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetFooter } from "@ethan/shared/ui/sheet";
import { MessageList } from "./chat/message-list";
import { mapDetailMessages } from "./chat/chat-helpers";
import { HeaderFillet } from "@/components/header-fillet";
import type { Message } from "@ethan/shared/chat/types";
import { Input } from "@ethan/shared/ui/input";
import { useSessionsFooterLayout } from "@ethan/shared/ui/use-sessions-footer-layout";


// 转义正则元字符，避免用户输入 ( [ * \ 等导致 new RegExp 抛 SyntaxError
const escapeReg = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
// 转义 HTML，避免 session.title / snippet 中的 <img onerror=...> 被 dangerouslySetInnerHTML 执行
const escapeHtml = (s: string) => s.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]!));
// 高亮搜索词：先 escapeHtml 文本，再用 escapeReg(search) 构造 RegExp 替换为 <span>
const highlight = (text: string, search: string) => {
  const q = search.trim();
  if (!q) return escapeHtml(text);
  const safe = escapeHtml(text);
  try {
    return safe.replace(new RegExp(escapeReg(q), 'gi'), m => `<span class="bg-yellow-500/30 text-yellow-500 rounded px-0.5">${m}</span>`);
  } catch {
    return safe;
  }
};

// 渠道筛选的聚合项：下拉内部的 key（避免 URL 里出现一长串逗号），
// 真正发给后端前映射成 source=acp,orca,pi_bridge,orca-pi（历史 acp / pi_bridge 老数据也能筛出来）。
const ACP_GROUP_KEY = "__acp_group__";
const ACP_GROUP_SOURCES = ["acp", "orca", "pi_bridge", "orca-pi"].join(",");

const SOURCE_FILTER_VALUES: Record<string, string> = {
  [ACP_GROUP_KEY]: "ACP / Orca",
  acp: "ACP",
  orca: "Orca",
  "orca-pi": "Orca (Pi)",
  pi_bridge: "Orca (Pi)",
  web: "Web",
  desktop: "桌面端",
  lark: "飞书",
  repl: "命令行",
  cli: "CLI",
  api: "API",
  heartbeat: "心跳",
  codex: "Codex",
  claude: "Claude Code",
  opencode: "OpenCode",
  "browser-extension": "浏览器插件",
};

/** 下拉选中的渠道值 → 传给后端的 source 参数（聚合项展开为多值，其余原样）。 */
const toSourceParam = (value: string | undefined): string | undefined =>
  !value ? undefined : value === ACP_GROUP_KEY ? ACP_GROUP_SOURCES : value;

/** 把 URL 上的 source 参数归一成下拉可识别的 value。 */
const normalizeSourceKey = (raw: string): string => {
  if (!raw) return "";
  if (raw === ACP_GROUP_KEY || raw === ACP_GROUP_SOURCES) return ACP_GROUP_KEY;
  return raw;
};

interface AllSessionsViewProps {
  onSelectSession: (id: string) => void;
}

export function AllSessionsView({ onSelectSession }: AllSessionsViewProps) {
  const { search: locationSearch } = useLocation();
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [confirmState, setConfirmState] = useState<{ open: boolean; id: string }>({ open: false, id: "" });
  const [modes, setModes] = useState<ModeEntry[]>([]);
  const [filterSource, setFilterSource] = useState<string>("");
  const [filterMode, setFilterMode] = useState<string>("__all__");
  // 排他筛选：点击后只显示该类会话（空串 = 不过滤）
  const [categoryFilter, setCategoryFilter] = useState<"" | "scheduled" | "heartbeat" | "images">("");
  const [cleanupLoading, setCleanupLoading] = useState(false);
  const [cleanupMsg, setCleanupMsg] = useState("");
  // ── 批量操作（多选）状态 ──
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchMsg, setBatchMsg] = useState("");
  const [batchConfirm, setBatchConfirm] = useState(false);
  const [previewSessionId, setPreviewSessionId] = useState<string | null>(null);
  const [previewMessages, setPreviewMessages] = useState<Message[]>([]);
  const [previewTitle, setPreviewTitle] = useState("");
  const [previewLoading, setPreviewLoading] = useState(false);
  // 归档预览：只读，不恢复进主库
  const [previewArchiveFile, setPreviewArchiveFile] = useState<string | null>(null);
  // ── 归档浏览（在「全部对话」底部逐库加载）──
  const [archives, setArchives] = useState<ArchiveEntry[] | null>(null);
  const [archiveIdx, setArchiveIdx] = useState(0);
  const [archivedSessions, setArchivedSessions] = useState<SessionInfo[]>([]);
  const [archiveOffset, setArchiveOffset] = useState(0);
  const [archiveTotal, setArchiveTotal] = useState(0);
  const [archiveLoading, setArchiveLoading] = useState(false);
  const [archiveMsg, setArchiveMsg] = useState("");
  const limit = 21;
  const viewRef = useSessionsFooterLayout(sessions.length > 0);

  // 侧栏分类入口通过 URL 参数进入：?category=scheduled|heartbeat|images 或 ?source=browser-extension。
  // 每次切换都先清空旧筛选再应用，避免残留上次选的渠道/模式导致结果为空。
  const applyCategoryFilter = useCallback((cat: string, src: string) => {
    setCategoryFilter(cat === "scheduled" || cat === "heartbeat" || cat === "images" ? cat : "");
    setFilterSource(normalizeSourceKey(src));
    setFilterMode("__all__");
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(locationSearch);
    applyCategoryFilter(params.get("category") || "", params.get("source") || "");
  }, [locationSearch, applyCategoryFilter]);

  useEffect(() => {
    const handler = (e: Event) => {
      const d = (e as CustomEvent).detail || {};
      applyCategoryFilter(d.category || "", d.source || "");
    };
    window.addEventListener("sessions:apply-filter", handler);
    return () => window.removeEventListener("sessions:apply-filter", handler);
  }, [applyCategoryFilter]);

  useEffect(() => {
    fetchModes().then(setModes).catch(() => {});
  }, []);

  const loadSessions = useCallback(async (pageNum: number, q: string, src: string, md: string, category: "" | "scheduled" | "heartbeat" | "images") => {
    setLoading(true);
    try {
      const offset = (pageNum - 1) * limit;
      const srcParam = toSourceParam(src);
      const modeParam = md === "__all__" ? undefined : (md === "__default__" ? "" : md);
      // 排他筛选：定时走服务端 category，心跳走前缀；图片走 has_images
      const prefixes = category === "heartbeat" ? "[心跳]" : undefined;
      if (q) {
        // 搜索：主库 + 全部归档库合并（跨库搜索）
        const data = await searchAllSessions(q, limit, offset, srcParam, modeParam, category === "", category === "", prefixes, category === "images" || undefined, true, category === "scheduled" ? "scheduled" : undefined);
        const t = (data as { total?: number }).total;
        if (t != null) setTotal(t);
        setSessions(category === "" ? data.sessions.filter(s => !isScheduledSession(s)) : data.sessions);
      } else {
        const data = await fetchSessions(limit, offset, q || undefined, srcParam, modeParam, category === "", category === "", prefixes, category === "images" || undefined, true, category === "scheduled" ? "scheduled" : undefined);
        const t = (data as SessionInfo[] & { total?: number }).total;
        if (t != null) setTotal(t);
        setSessions(category === "" ? data.filter(s => !isScheduledSession(s)) : data);
      }
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  }, []);

  const resetArchiveBrowse = useCallback(() => {
    setArchives(null);
    setArchiveIdx(0);
    setArchiveOffset(0);
    setArchivedSessions([]);
    setArchiveTotal(0);
    setArchiveMsg("");
  }, []);

  useEffect(() => {
    resetArchiveBrowse();
  }, [search, filterSource, filterMode, categoryFilter, page, resetArchiveBrowse]);

  useEffect(() => {
    const q = search.trim();
    const timer = setTimeout(() => {
      setPage(1);
      loadSessions(1, q, filterSource, filterMode, categoryFilter);
    }, 300);
    return () => clearTimeout(timer);
  }, [search, filterSource, filterMode, categoryFilter, loadSessions]);

  useEffect(() => {
    if (page > 1) {
      loadSessions(page, search.trim(), filterSource, filterMode, categoryFilter);
    }
  }, [page, search, filterSource, filterMode, categoryFilter, loadSessions]);

  // Poll for new sessions every 3s（搜索/筛选/非第一页/批量选择时暂停，避免轮询结果覆盖当前视图或清掉选中态）
  useEffect(() => {
    const interval = setInterval(async () => {
      if (page !== 1 || selectMode) return;
      if (search.trim() || filterSource || filterMode !== "__all__" || categoryFilter) return;
      try {
        const data = await fetchSessions(limit, 0, undefined, undefined, undefined, true, true, undefined, undefined, true);
        const visible = data.filter(s => !isScheduledSession(s));
        setSessions(prev => {
          const changed = visible.length !== prev.length ||
            visible.some((s, i) => s.updated_at !== prev[i]?.updated_at || s.title !== prev[i]?.title);
          return changed ? visible : prev;
        });
      } catch {}
    }, 3000);
    return () => clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, search, filterSource, filterMode, categoryFilter, selectMode]);

  const commitRename = async (id: string) => {
    const title = editingTitle.trim();
    if (title) {
      await renameSession(id, title);
      setSessions(prev => prev.map(s => s.id === id ? { ...s, title } : s));
    }
    setEditingId(null);
  };

  const handleDelete = (id: string) => {
    setConfirmState({ open: true, id });
  };

  // 完成/取消完成：在标题前加/去 ✅ 前缀（复用 rename 接口改 title），与侧边栏行为一致
  const handleToggleDone = async (id: string, title: string, e: React.MouseEvent) => {
    e.stopPropagation();
    // 兜底：标题恰好只剩 "✅" 时去掉前缀会变空串（后端 400），回退为默认标题
    const newTitle = title.startsWith("✅")
      ? title.replace(/^✅\s*/, "") || "新对话"
      : `✅ ${title}`;
    try {
      await renameSession(id, newTitle);
    } catch {
      alert("操作失败，请稍后重试");
      return;
    }
    setSessions((prev) =>
      prev.map((s) => (s.id === id ? { ...s, title: newTitle } : s))
    );
    window.dispatchEvent(new CustomEvent("sessions:refresh"));
  };

  const handleTogglePin = async (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    const session = sessions.find((s) => s.id === id);
    const isPinned = !!(session?.pinned_at && session.pinned_at > 0);
    if (isPinned) {
      await unpinSession(id);
      setSessions((prev) => prev.map((s) => s.id === id ? { ...s, pinned_at: 0 } : s));
    } else {
      await pinSession(id);
      setSessions((prev) => prev.map((s) => s.id === id ? { ...s, pinned_at: Date.now() / 1000 } : s));
    }
    window.dispatchEvent(new CustomEvent("sessions:refresh"));
  };

  const handlePreviewSession = async (session: SessionInfo) => {
    const id = session.id;
    setPreviewSessionId(id);
    setPreviewLoading(true);
    setPreviewMessages([]);
    setPreviewArchiveFile(session.archive_file ?? null);
    try {
      const detail = session.archive_file
        ? await fetchArchiveSession(session.archive_file, id)
        : await fetchSession(id);
      setPreviewTitle(detail.title || "");
      setPreviewMessages(mapDetailMessages(detail));
    } catch {
      // 归档会话预览失败只提示，不跳主库（它本来就不在主库）
      if (!session.archive_file) {
        onSelectSession(id);
        setPreviewSessionId(null);
      } else {
        setPreviewTitle(session.title || "归档对话");
      }
    } finally {
      setPreviewLoading(false);
    }
  };

  const loadMoreArchived = async () => {
    if (archiveLoading) return;
    const q = search.trim();
    if (q) return;
    setArchiveLoading(true);
    try {
      let list = archives;
      if (list === null) {
        const res = await listArchives();
        // 最新优先：用完 archive 列表倒序（listArchives 按起始日期升序）
        list = [...res.archives].reverse();
        setArchives(list);
        setArchiveIdx(0);
        setArchiveOffset(0);
        setArchiveTotal(0);
        setArchivedSessions([]);
        if (list.length === 0) {
          setArchiveMsg("暂无已归档会话");
          return;
        }
      }
      let idx = archiveIdx;
      let offset = archiveOffset;
      // 当前库已读完：切到下一个（更早的）备份
      if (list.length > 0 && idx < list.length && archiveTotal > 0 && offset >= archiveTotal) {
        idx += 1;
        offset = 0;
      }
      if (idx >= list.length) {
        setArchiveMsg("全部归档会话已加载完");
        return;
      }
      const modeParam = filterMode === "__all__" ? undefined : (filterMode === "__default__" ? "" : filterMode);
      const prefixes = categoryFilter === "heartbeat" ? "[心跳]" : undefined;
      const current = list[idx];
      const data = await fetchArchiveSessions(current.file, limit, offset, q || undefined, toSourceParam(filterSource), modeParam, categoryFilter === "", categoryFilter === "", prefixes, categoryFilter === "images" || undefined, true, categoryFilter === "scheduled" ? "scheduled" : undefined);
      const incoming = categoryFilter === "" ? data.sessions.filter(s => !isScheduledSession(s)) : data.sessions;
      setArchivedSessions(prev => {
        const seen = new Set([...sessions.map(s => s.id), ...prev.map(s => s.id)]);
        return [...prev, ...incoming.filter(s => !seen.has(s.id))];
      });
      const nextOffset = offset + data.sessions.length;
      setArchiveIdx(idx);
      setArchiveOffset(nextOffset);
      setArchiveTotal(data.total);
      const range = `${current.start_date}~${current.end_date}`;
      if (nextOffset >= data.total) {
        setArchiveMsg(idx + 1 >= list.length
          ? `已读完归档 ${range}，全部归档会话已加载完`
          : `已读完归档 ${range}，再次点击加载下一个备份`);
      } else {
        setArchiveMsg(`已从归档 ${range} 加载 ${incoming.length} 条（${Math.min(nextOffset, data.total)}/${data.total}）`);
      }
    } catch (e) {
      console.error(e);
      setArchiveMsg("归档会话加载失败");
    } finally {
      setArchiveLoading(false);
    }
  };

  const doDelete = async () => {
    const id = confirmState.id;
    setConfirmState({ open: false, id: "" });
    await deleteSession(id);
    setSessions(prev => prev.filter(s => s.id !== id));
    setArchivedSessions(prev => prev.filter(s => s.id !== id));
  };

  const doCleanup = async () => {
    setCleanupLoading(true);
    setCleanupMsg("");
    try {
      const result = await cleanupTrivialSessions();
      if (result.deleted > 0) {
        setCleanupMsg(`已清理 ${result.deleted} 个无意义对话`);
        loadSessions(1, search.trim(), filterSource, filterMode, categoryFilter);
        window.dispatchEvent(new CustomEvent("sessions:refresh"));
      } else {
        setCleanupMsg("没有需要清理的对话");
      }
    } catch {
      setCleanupMsg("清理失败");
    } finally {
      setCleanupLoading(false);
      setTimeout(() => setCleanupMsg(""), 4000);
    }
  };

  // ── 批量操作（多选） ──────────────────────────────────────────────
  const exitSelectMode = () => {
    setSelectMode(false);
    setSelectedIds(new Set());
    setBatchMsg("");
  };

  const toggleSelect = (id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allSelected = sessions.length > 0 && sessions.every(s => selectedIds.has(s.id));
  const toggleSelectAll = () => {
    setSelectedIds(allSelected ? new Set() : new Set(sessions.map(s => s.id)));
  };

  const reloadAndRefresh = () => {
    loadSessions(page, search.trim(), filterSource, filterMode, categoryFilter);
    window.dispatchEvent(new CustomEvent("sessions:refresh"));
  };

  // 批量删除：单次确认；服务端返回真实删除数与「列表已过期」的 missing 数
  const doBatchDelete = async () => {
    setBatchConfirm(false);
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    setBatchBusy(true);
    try {
      const { deleted, missing } = await deleteSessionsBatch(ids);
      setBatchMsg(missing > 0 ? `已删除 ${deleted} 个，另有 ${missing} 个已不存在` : `已删除 ${deleted} 个对话`);
      setSelectedIds(new Set());
      reloadAndRefresh();
    } catch {
      setBatchMsg("批量删除失败，请稍后重试");
    } finally {
      setBatchBusy(false);
      setTimeout(() => setBatchMsg(""), 4000);
    }
  };

  const doBatchToggleDone = async (done: boolean) => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    setBatchBusy(true);
    try {
      const { updated, missing, skipped } = await toggleDoneSessionsBatch(ids, done);
      const parts = [`已${done ? "标记完成" : "取消完成"} ${updated} 个`];
      if (missing > 0) parts.push(`${missing} 个已不存在`);
      if (skipped > 0) parts.push(`${skipped} 个系统会话已跳过`);
      setBatchMsg(parts.join("，"));
      setSelectedIds(new Set());
      reloadAndRefresh();
    } catch {
      setBatchMsg("批量操作失败，请稍后重试");
    } finally {
      setBatchBusy(false);
      setTimeout(() => setBatchMsg(""), 4000);
    }
  };

  return (
    <div ref={viewRef} className="sessions-view flex-1 flex flex-col h-full min-h-0 bg-background overflow-hidden">
      <ConfirmDialog
        open={confirmState.open}
        title="删除对话"
        description="确定要删除这个对话吗？此操作无法撤销。"
        confirmLabel="删除"
        onConfirm={doDelete}
        onCancel={() => setConfirmState({ open: false, id: "" })}
      />
      <ConfirmDialog
        open={batchConfirm}
        title={`删除 ${selectedIds.size} 个对话`}
        description={`确定要删除选中的 ${selectedIds.size} 个对话吗？此操作无法撤销。`}
        confirmLabel="删除"
        onConfirm={doBatchDelete}
        onCancel={() => setBatchConfirm(false)}
      />
      <div className="sessions-view__body">
        <div className="sessions-view__top">
          <div className="relative p-4 border-b border-border bg-sidebar flex items-center justify-between gap-3 shrink-0 flex-wrap">
            <HeaderFillet />
            <h1 className="text-lg font-semibold shrink-0">全部对话 <span className="text-sm font-normal text-muted-foreground ml-1">({total})</span></h1>
            <div className="flex items-center gap-2 flex-wrap">
              <Button
                variant={selectMode ? "default" : "outline"}
                size="sm"
                className="h-8 text-xs px-2.5"
                onClick={() => (selectMode ? exitSelectMode() : setSelectMode(true))}
                title="进入批量操作：勾选多个对话后统一删除 / 标记完成"
              >
                <ListChecks className="h-3.5 w-3.5 mr-1" />
                {selectMode ? "退出批量" : "批量操作"}
              </Button>
              <Button
                variant="ghost"
                size="sm"
                className="h-8 text-xs px-2.5 text-muted-foreground hover:text-foreground"
                disabled={cleanupLoading}
                onClick={doCleanup}
                title="清理试探性对话（hi/hello/你是谁/测试等）"
              >
                <Eraser className="h-3.5 w-3.5 mr-1" />
                {cleanupLoading ? "清理中…" : "清理无意义对话"}
              </Button>
              {cleanupMsg && (
                <span className="text-xs text-muted-foreground">{cleanupMsg}</span>
              )}
              {/* 定时/心跳/图片：互斥的排他筛选，选中后只显示该类会话 */}
              {([
                ["scheduled", "定时"],
                ["heartbeat", "心跳"],
                ["images", "图片"],
              ] as const).map(([value, label]) => (
                <Button
                  key={value}
                  variant={categoryFilter === value ? "default" : "outline"}
                  size="sm"
                  className="h-8 text-xs px-2.5"
                  onClick={() => setCategoryFilter(v => (v === value ? "" : value))}
                >
                  {label}
                </Button>
              ))}
              {/* 渠道筛选 */}
              <Select value={filterSource || "__all__"} onValueChange={(v) => { if (v) setFilterSource(v === "__all__" ? "" : v); }}>
                <SelectTrigger className="h-8 text-xs w-auto min-w-[88px] gap-1">
                  <SelectValue placeholder="渠道">
                    {(v: string) => ({ __all__: "全部渠道", ...SOURCE_FILTER_VALUES }[v] ?? "渠道")}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__all__" className="text-xs">全部渠道</SelectItem>
                  <SelectItem value={ACP_GROUP_KEY} className="text-xs">ACP / Orca</SelectItem>
                  <SelectItem value="acp" className="text-xs">ACP</SelectItem>
                  <SelectItem value="orca" className="text-xs">Orca</SelectItem>
                  <SelectItem value="orca-pi" className="text-xs">Orca (Pi)</SelectItem>
                  <SelectItem value="pi_bridge" className="text-xs">Orca (Pi)</SelectItem>
                  <SelectItem value="web" className="text-xs">Web</SelectItem>
                  <SelectItem value="desktop" className="text-xs">桌面端</SelectItem>
                  <SelectItem value="browser-extension" className="text-xs">浏览器插件</SelectItem>
                  <SelectItem value="lark" className="text-xs">飞书</SelectItem>
                  <SelectItem value="repl" className="text-xs">命令行</SelectItem>
                  <SelectItem value="cli" className="text-xs">CLI</SelectItem>
                  <SelectItem value="api" className="text-xs">API</SelectItem>
                  <SelectItem value="heartbeat" className="text-xs">心跳</SelectItem>
                  <SelectItem value="codex" className="text-xs">Codex</SelectItem>
                  <SelectItem value="claude" className="text-xs">Claude Code</SelectItem>
                  <SelectItem value="opencode" className="text-xs">OpenCode</SelectItem>
                </SelectContent>
              </Select>
              {/* 模式筛选（数据驱动：默认 + 各对话模式） */}
              <Select value={filterMode} onValueChange={(v) => { if (v) setFilterMode(v); }}>
                <SelectTrigger className="h-8 text-xs w-auto min-w-[88px] gap-1">
                  <SelectValue placeholder="模式">
                    {(v: string) => {
                      if (v === "__all__") return "全部模式";
                      const cur = modes.find((m) => (m.key || "__default__") === v);
                      if (!cur) return "模式";
                      return (
                        <span className="inline-flex items-center gap-1">
                          {cur.icon && <span>{cur.icon}</span>}
                          <span>{cur.label}</span>
                        </span>
                      );
                    }}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__all__" className="text-xs">全部模式</SelectItem>
                  {modes.map((m) => (
                    <SelectItem key={m.key || "__default__"} value={m.key || "__default__"} className="text-xs">
                      <span className="inline-flex items-center gap-1">
                        {m.icon && <span>{m.icon}</span>}
                        <span>{m.label}</span>
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="relative w-56">
                <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                <Input
                  placeholder="搜索对话..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  className="pl-9 bg-background h-8 text-sm"
                />
              </div>
            </div>
          </div>

          {/* 批量操作条：仅在多选模式出现 */}
          {selectMode && (
            <div className="flex items-center gap-2 flex-wrap px-4 py-2.5 border-b border-border bg-primary/5 shrink-0">
              <span className="text-xs font-medium">已选 {selectedIds.size} 项</span>
              <Button variant="outline" size="sm" className="h-7 text-xs px-2" onClick={toggleSelectAll}>
                {allSelected ? "取消全选" : "全选本页"}
              </Button>
              <span className="w-px h-5 bg-border mx-0.5" />
              <Button
                variant="outline"
                size="sm"
                className="h-7 text-xs px-2"
                disabled={batchBusy || selectedIds.size === 0}
                onClick={() => doBatchToggleDone(true)}
              >
                <CircleCheck className="h-3.5 w-3.5 mr-1" />
                标记完成
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7 text-xs px-2"
                disabled={batchBusy || selectedIds.size === 0}
                onClick={() => doBatchToggleDone(false)}
              >
                取消完成
              </Button>
              <Button
                variant="destructive"
                size="sm"
                className="h-7 text-xs px-2"
                disabled={batchBusy || selectedIds.size === 0}
                onClick={() => setBatchConfirm(true)}
              >
                <Trash2 className="h-3.5 w-3.5 mr-1" />
                删除
              </Button>
              {batchBusy && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
              {batchMsg && <span className="text-xs text-muted-foreground">{batchMsg}</span>}
              <Button
                variant="ghost"
                size="sm"
                className="h-7 text-xs px-2 ml-auto text-muted-foreground"
                onClick={exitSelectMode}
              >
                退出
              </Button>
            </div>
          )}
        </div>

        <div className="sessions-view__list flex-1 p-4">
          {loading && sessions.length === 0 && archivedSessions.length === 0 ? (
            <div className="flex items-center justify-center h-full">
              <Loader2 className="h-8 w-8 animate-spin text-primary" />
            </div>
          ) : sessions.length === 0 && archivedSessions.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-full text-muted-foreground">
              <MessageSquare className="h-12 w-12 mb-4 opacity-20" />
              <p>未找到相关对话</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
              {[...sessions, ...archivedSessions].map((session) => {
                const sourceLabel: Record<string, string> = { lark: "飞书", repl: "命令行", cli: "CLI", api: "API", web: "Web", desktop: "桌面端", heartbeat: "心跳", codex: "Codex", claude: "Claude Code", opencode: "OpenCode", "browser-extension": "浏览器插件", acp: "ACP", orca: "Orca", "orca-pi": "Orca (Pi)", pi_bridge: "Orca (Pi)" };
                const sourceColor: Record<string, string> = {
                  lark: "bg-blue-500/15 text-blue-600 dark:text-blue-400",
                  repl: "bg-purple-500/15 text-purple-600 dark:text-purple-400",
                  cli: "bg-purple-500/15 text-purple-600 dark:text-purple-400",
                  api: "bg-indigo-500/15 text-indigo-600 dark:text-indigo-400",
                  web: "bg-green-500/15 text-green-600 dark:text-green-400",
                  desktop: "bg-cyan-500/15 text-cyan-600 dark:text-cyan-400",
                  heartbeat: "bg-orange-500/15 text-orange-600 dark:text-orange-400",
                  codex: "bg-teal-500/15 text-teal-600 dark:text-teal-400",
                  claude: "bg-amber-500/15 text-amber-600 dark:text-amber-400",
                  opencode: "bg-rose-500/15 text-rose-600 dark:text-rose-400",
                  acp: "bg-violet-500/15 text-violet-600 dark:text-violet-400",
                  orca: "bg-blue-500/15 text-blue-600 dark:text-blue-400",
                  "orca-pi": "bg-blue-500/15 text-blue-600 dark:text-blue-400",
                  pi_bridge: "bg-blue-500/15 text-blue-600 dark:text-blue-400",
                };
                const src = session.source || "web";
                // mode 分类的图标/配色（默认模式不展示徽标）
                const modeAccentRing: Record<string, string> = {
                  blue: "ring-blue-500/30 bg-blue-500/10 text-blue-600 dark:text-blue-400",
                  pink: "ring-pink-500/30 bg-pink-500/10 text-pink-600 dark:text-pink-400",
                  amber: "ring-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400",
                  neutral: "ring-border bg-muted text-muted-foreground",
                };
                const curMode = session.mode ? modes.find((m) => m.key === session.mode) : undefined;
                const modeRing = curMode ? (modeAccentRing[curMode.accent] ?? modeAccentRing.neutral) : "ring-border bg-muted/60 text-muted-foreground";
                return (
                  <div
                    key={session.id}
                    onClick={() => (selectMode && !session.is_archived ? toggleSelect(session.id) : handlePreviewSession(session))}
                    className={`group relative p-4 rounded-2xl border bg-card transition-all duration-200 cursor-pointer flex flex-col min-h-[112px] ${
                      selectMode && selectedIds.has(session.id)
                        ? "border-primary ring-1 ring-primary/40 shadow-lg shadow-primary/5"
                        : "border-border hover:border-primary/40 hover:shadow-lg hover:shadow-primary/5 hover:-translate-y-0.5"
                    }`}
                  >
                    {/* 多选模式下右上角显示勾选框（原生 checkbox，与设置页风格一致） */}
                    {selectMode && !session.is_archived && (
                      <Checkbox
                        className="absolute top-3 right-3 z-10 cursor-pointer"
                        checked={selectedIds.has(session.id)}
                        onCheckedChange={() => toggleSelect(session.id)}
                        onClick={(e) => e.stopPropagation()}
                        aria-label="选择对话"
                      />
                    )}
                    {!selectMode && !session.is_archived && hasUnread(session) && (
                      <UnreadDot className="absolute top-3 right-3 ring-4 ring-card group-hover:opacity-0 transition-opacity" />
                    )}
                    <div className="flex items-start gap-2.5 mb-1">
                      {/* mode/会话 图标头像 */}
                      <div className={`shrink-0 h-9 w-9 rounded-xl ring-1 flex items-center justify-center text-base ${modeRing}`}>
                        {curMode?.icon || <MessageSquare className="h-4 w-4 opacity-60" />}
                      </div>
                      {session.is_archived ? (
                        <h3
                          className="font-semibold text-sm text-card-foreground line-clamp-2 leading-snug group-hover:text-primary transition-colors flex-1 min-w-0 pt-0.5"
                          dangerouslySetInnerHTML={{ __html: highlight(scheduledSessionTitle(session.title), search) }}
                        />
                      ) : editingId === session.id ? (
                        <div className="flex items-center gap-1 flex-1 min-w-0" onClick={e => e.stopPropagation()}>
                          <Input
                            autoFocus
                            value={editingTitle}
                            onChange={e => setEditingTitle(e.target.value)}
                            onKeyDown={e => {
                              if (e.key === "Enter") commitRename(session.id);
                              if (e.key === "Escape") setEditingId(null);
                            }}
                            className="h-auto flex-1 min-w-0 bg-transparent outline-none border-b border-primary text-sm font-medium"
                          />
                          <Button variant="ghost" size="icon-xs" onClick={e => { e.stopPropagation(); commitRename(session.id); }} className="size-6 shrink-0 rounded px-0 text-primary hover:bg-transparent hover:text-primary"><Check className="h-3.5 w-3.5" /></Button>
                          <Button variant="ghost" size="icon-xs" onClick={e => { e.stopPropagation(); setEditingId(null); }} className="size-6 shrink-0 rounded px-0 text-muted-foreground hover:bg-transparent hover:text-muted-foreground"><X className="h-3.5 w-3.5" /></Button>
                        </div>
                      ) : (
                        <h3
                          className="font-semibold text-sm text-card-foreground line-clamp-2 leading-snug group-hover:text-primary transition-colors flex-1 min-w-0 pt-0.5"
                          dangerouslySetInnerHTML={{
                            __html: highlight(scheduledSessionTitle(session.title), search)
                          }}
                        />
                      )}
                      {!session.is_archived && (
                      <div className={`flex items-center gap-0.5 transition-opacity shrink-0 ${selectMode ? "hidden" : "opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100"}`}>
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          onClick={e => handleTogglePin(session.id, e)}
                          className="size-7 rounded-lg p-1.5 text-muted-foreground hover:bg-primary/10 hover:text-primary"
                          title={session.pinned_at && session.pinned_at > 0 ? "取消置顶" : "置顶"}
                        >
                          {session.pinned_at && session.pinned_at > 0
                            ? <PinOff className="h-3.5 w-3.5" />
                            : <Pin className="h-3.5 w-3.5" />}
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          onClick={e => handleToggleDone(session.id, session.title, e)}
                          className="size-7 rounded-lg p-1.5 text-muted-foreground hover:bg-primary/10 hover:text-primary"
                          title={session.title.startsWith("✅") ? "取消完成标记（仅标识标题，会话仍可继续聊）" : "标记完成（仅标识标题，会话仍可继续聊）"}
                        >
                          <CircleCheck className={`h-3.5 w-3.5 ${session.title.startsWith("✅") ? "text-primary" : ""}`} />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          onClick={e => { e.stopPropagation(); setEditingTitle(session.title); setEditingId(session.id); }}
                          className="size-7 rounded-lg p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                        >
                          <Pencil className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          onClick={e => { e.stopPropagation(); handleDelete(session.id); }}
                          className="size-7 rounded-lg p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                      )}
                    </div>

                    {session.snippet && (
                      <p
                        className="text-xs text-muted-foreground/70 line-clamp-1 mb-2 pl-[46px]"
                        dangerouslySetInnerHTML={{
                          __html: highlight(session.snippet.slice(0, 40), search)
                        }}
                      />
                    )}

                    <div className="flex items-center gap-1.5 mt-auto flex-wrap pl-[46px]">
                      {session.is_archived && (
                        <Badge variant="outline" className="text-[10px] px-1.5 py-0 h-4 font-medium text-muted-foreground border-dashed" title={session.archive_file || ""}>
                          已归档
                        </Badge>
                      )}
                      <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-medium ${sourceColor[src] || sourceColor.web}`}>
                        {sourceLabel[src] || src}
                      </span>
                      {curMode && (
                        <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-medium inline-flex items-center gap-0.5 ${modeAccentRing[curMode.accent] ?? modeAccentRing.neutral}`}>
                          <span>{curMode.icon}</span>{curMode.label}
                        </span>
                      )}
                      <span className="text-[10px] text-muted-foreground">
                        {format(session.updated_at * 1000, "MM-dd HH:mm")}
                      </span>
                      <span className="text-[10px] text-muted-foreground ml-auto truncate max-w-[100px]">
                        {session.model.split('/').pop() || session.model}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

        </div>
      </div>

      {/* 底栏独立于会话列表滚动，加载更多时操作仍留在原处。 */}
      <footer className="sessions-footer shrink-0 px-4 pb-5 pt-4">
        <div className="sessions-footer__cq">
          <div className="sessions-footer__row">
            {sessions.length > 0 && (() => {
              const totalPages = Math.max(1, Math.ceil(total / limit));
              return (
                <div className="sessions-footer__pager flex items-center gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setPage(p => Math.max(1, p - 1))}
                    disabled={page === 1 || loading}
                  >
                    <ChevronLeft className="h-4 w-4 mr-1" /> 上一页
                  </Button>
                  <span className="text-sm text-muted-foreground px-3 whitespace-nowrap">
                    {page} / {totalPages}
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                    disabled={page >= totalPages || loading}
                  >
                    下一页 <ChevronRight className="h-4 w-4 ml-1" />
                  </Button>
                </div>
              );
            })()}
            <Button
              variant="outline"
              size="sm"
              className="sessions-footer__archive"
              onClick={loadMoreArchived}
              disabled={archiveLoading || !!search.trim() || (archives !== null && archiveIdx >= archives.length)}
            >
              {archiveLoading ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}
              加载已归档会话
            </Button>
          </div>
        </div>
        {(archives !== null && archiveIdx < archives.length && archives.length > 0) ||
        (archives !== null && archivedSessions.length === 0 && archiveLoading === false && archiveMsg) ||
        (archiveMsg && archivedSessions.length > 0) ? (
          <div className="sessions-footer__messages mt-1.5 flex flex-col items-center gap-1.5">
            {archives !== null && archiveIdx < archives.length && archives.length > 0 && (
              <span className="text-[11px] text-muted-foreground">
                当前归档：{archives[archiveIdx].start_date} ~ {archives[archiveIdx].end_date}
              </span>
            )}
            {archives !== null && archivedSessions.length === 0 && archiveLoading === false && archiveMsg && (
              <span className="text-[11px] text-muted-foreground">{archiveMsg}</span>
            )}
            {archiveMsg && archivedSessions.length > 0 && (
              <span className="text-[11px] text-muted-foreground">{archiveMsg}</span>
            )}
          </div>
        ) : null}
      </footer>

      <Sheet open={previewSessionId != null} onOpenChange={(open) => {
        if (!open) { setPreviewSessionId(null); setPreviewMessages([]); setPreviewArchiveFile(null); }
      }}>
        <SheetContent side="right" className="sm:!max-w-none w-[820px] max-w-[90vw] p-0 flex flex-col">
          <SheetHeader className="px-4 pt-4 pb-2 border-b shrink-0">
            <SheetTitle className="line-clamp-1">{previewTitle || "对话预览"}</SheetTitle>
          </SheetHeader>
          <div className="flex flex-col flex-1 min-h-0 relative">
            {previewLoading ? (
              <div className="flex items-center justify-center h-full">
                <Loader2 className="h-6 w-6 animate-spin text-primary" />
              </div>
            ) : (
              <MessageList
                messages={previewMessages}
                streaming={false}
                sessionId={previewSessionId}
                fetchIntermediate={previewArchiveFile ? (sid, mid) => fetchArchiveMessageIntermediate(previewArchiveFile, sid, mid) : undefined}
                fetchToolRaw={previewArchiveFile ? (sid, mid, idx, field, tcId) => fetchArchiveToolRaw(previewArchiveFile, sid, mid, idx, field, tcId) : undefined}
              />
            )}
          </div>
          <SheetFooter className="px-4 py-3 border-t shrink-0">
            {previewArchiveFile ? (
              <div className="space-y-1.5 text-center">
                <Button className="w-full" disabled>已归档会话（只读预览）</Button>
                <p className="text-[11px] text-muted-foreground">该会话位于归档备份 {previewArchiveFile}，暂不支持直接进入</p>
              </div>
            ) : (
              <Button className="w-full" onClick={() => {
                const id = previewSessionId;
                setPreviewSessionId(null);
                if (id) onSelectSession(id);
              }}>
                进入对话
              </Button>
            )}
          </SheetFooter>
        </SheetContent>
      </Sheet>
    </div>
  );
}
