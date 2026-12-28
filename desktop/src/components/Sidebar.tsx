import { useState, useEffect, useCallback, useRef } from "react";
import { useNavigate, useLocation } from "react-router-dom"
import { Plus, Trash2, Search, Settings, Book, BookOpen, Pencil, Check, X, Home, Wrench, RefreshCw, Loader2, Pin, PinOff, FileText } from "lucide-react";
import { Clock, Database, CalendarDays } from "lucide-react";
import { Ellipsis, CircleCheck } from "lucide-react";
import { ConfirmDialog } from "@ethan/shared/components/confirm-dialog";
import { ServerSwitcher } from "@ethan/shared/components/server-switcher";
import { activeSessionIdFromPathname } from "@ethan/shared/lib/routes";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@ethan/shared/ui/dropdown-menu";
import {
  Tooltip,
  TooltipTrigger,
  TooltipContent,
  TooltipProvider,
} from "@ethan/shared/ui/tooltip";
import { useSidebar } from "@/components/layout-shell";
import { useScrollbarAutoHide } from "@ethan/shared/lib/scrollbar-autohide";
import { open as openExternal } from "@tauri-apps/plugin-shell";
import { getVersion as getTauriAppVersion } from "@tauri-apps/api/app";
import { Button } from "@ethan/shared/ui/button";
import { Separator } from "@ethan/shared/ui/separator";
import {
  SessionInfo,
  getServerUrl,
  getAuthToken,
  fetchSessions,
  isScheduledSession,
  scheduledSessionTitle,
  fetchSchedules,
  fetchPoll,
  deleteSession,
  renameSession,
  regenSessionTitle,
  createSession,
  fetchModes,
  pinSession,
  unpinSession,
  fetchPinnedSessions,
  markSessionRead,
  type ModeEntry,
} from "@/lib/api";
import { hasUnread, withReadMark } from "@ethan/shared/lib/unread";
import { UnreadDot } from "@ethan/shared/components/unread-dot";
import { useServerHealth } from "@/lib/use-server-health";
import { Input } from "@ethan/shared/ui/input";

export function Sidebar() {
  const navigate = useNavigate();
  const { pathname: pathname } = useLocation();
  const { setSidebarOpen } = useSidebar();

  // Close sidebar on mobile after navigating
  const goTo = (path: string) => {
    navigate(path);
    if (window.innerWidth < 768) setSidebarOpen(false);
  };

  // 分类的全部列表：进入「全部对话」并自动应用对应筛选
  const openAllSessions = (params?: { category?: string; source?: string }) => {
    // 已停留在 /sessions 时 URL 可能不变，用事件保证每次都重新应用筛选
    window.dispatchEvent(new CustomEvent("sessions:apply-filter", {
      detail: { category: params?.category || "", source: params?.source || "" },
    }));
    if (!params) { goTo("/sessions"); return; }
    const q = new URLSearchParams();
    if (params.category) q.set("category", params.category);
    if (params.source) q.set("source", params.source);
    goTo(`/sessions?${q.toString()}`);
  };

  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [pinnedSessions, setPinnedSessions] = useState<SessionInfo[]>([]);
  const [scheduleGroupSessions, setScheduleGroupSessions] = useState<SessionInfo[]>([]);
  const [heartbeatGroupSessions, setHeartbeatGroupSessions] = useState<SessionInfo[]>([]);
  const [extensionSessions, setExtensionSessions] = useState<SessionInfo[]>([]);
  const [activeSessions, setActiveSessions] = useState<Set<string>>(new Set());

  // 监听 ChatView 广播的标题更新事件，立即同步左侧列表（不等下次轮询）
  useEffect(() => {
    const handler = (e: Event) => {
      const { sessionId, title } = (e as CustomEvent).detail || {};
      if (!sessionId || !title) return;
      const patch = (prev: SessionInfo[]) => prev.map(s => s.id === sessionId ? { ...s, title } : s);
      setSessions(patch);
      setPinnedSessions(patch);
      setScheduleGroupSessions(patch);
      setHeartbeatGroupSessions(patch);
      setExtensionSessions(patch);
    };
    window.addEventListener("session:title-updated", handler);
    return () => window.removeEventListener("session:title-updated", handler);
  }, []);

  useEffect(() => {
    const handler = () => {
      fetchSessions(50, 0, undefined, undefined, undefined, true, true, undefined, undefined, true)
        .then(setSessions).catch(() => {});
      fetchPinnedSessions().then(setPinnedSessions).catch(() => {});
    };
    window.addEventListener("sessions:refresh", handler);
    return () => window.removeEventListener("sessions:refresh", handler);
  }, []);
  const [sessionSearch, setSessionSearch] = useState("");
  const [searchLoading, setSearchLoading] = useState(false);
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [regeneratingId, setRegeneratingId] = useState<string | null>(null);
  // 当前打开「更多操作」菜单的会话 id：菜单打开期间保持按钮区可见，
  // 否则鼠标移到菜单上时 group-hover 失效、trigger 被 display:none，
  // 浮层失去锚点坐标会跳到屏幕左上角
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [loadingSessionId, setLoadingSessionId] = useState<string | null>(null);
  const [confirmState, setConfirmState] = useState<{ open: boolean; id: string }>({ open: false, id: "" });
  const [normalExpanded, setNormalExpanded] = useState(true);
  const [pinnedExpanded, setPinnedExpanded] = useState(() => {
    if (typeof window === "undefined") return true;
    return localStorage.getItem("ethan_sidebar_pinned_expanded") !== "0";
  });
  const [scheduleExpanded, setScheduleExpanded] = useState(() => {
    if (typeof window === "undefined") return false;
    return localStorage.getItem("ethan_sidebar_schedule_expanded") === "1";
  });
  const [heartbeatExpanded, setHeartbeatExpanded] = useState(() => {
    if (typeof window === "undefined") return false;
    return localStorage.getItem("ethan_sidebar_heartbeat_expanded") === "1";
  });
  const [extensionExpanded, setExtensionExpanded] = useState(() => {
    if (typeof window === "undefined") return false;
    return localStorage.getItem("ethan_sidebar_extension_expanded") !== "0";
  });
  const [schedules, setSchedules] = useState<any[]>([]);
  const [modes, setModes] = useState<ModeEntry[]>([]);
  const [lastSeenSchedule, setLastSeenSchedule] = useState(() => {
    if (typeof window !== "undefined") {
      return Number(localStorage.getItem("ethan_last_seen_schedule") || "0");
    }
    return 0;
  });

  // Derive active session id from pathname: /chat/[id]（规则见 shared/lib/routes.ts，
  // 会排除虚拟路由 /chat/new，避免把 "new" 当成会话 id 去 markSessionRead）
  const activeSessionId = activeSessionIdFromPathname(pathname);

  // 会话加载完成后清除 loading 指示
  useEffect(() => {
    const handler = (e: Event) => {
      const { sessionId } = (e as CustomEvent).detail || {};
      if (sessionId && sessionId === loadingSessionId) {
        setLoadingSessionId(null);
      }
    };
    window.addEventListener("session:loaded", handler);
    // 超时保护：5s 后强制清除，避免 loading 卡死
    const timeout = loadingSessionId ? setTimeout(() => setLoadingSessionId(null), 5000) : undefined;
    return () => {
      window.removeEventListener("session:loaded", handler);
      if (timeout) clearTimeout(timeout);
    };
  }, [loadingSessionId]);

  // Derive active view from pathname
  const activeView = pathname === "/" || pathname.startsWith("/chat")
    ? "chat"
    : pathname.slice(1).replace(/\/$/, ""); // "memory", "knowledge", etc.

  // 未读红点：打开/切换会话时立即标记已读（乐观清除红点，不等轮询）。
  // 轮询/分组刷新若发现正在查看的会话又有新消息（后台回复实时到达），
  // 同样推进水位，保证当前会话永不亮红点。
  const activeSessionIdRef = useRef(activeSessionId);
  activeSessionIdRef.current = activeSessionId;

  useEffect(() => {
    if (!activeSessionId) return;
    const patch = (list: SessionInfo[]) =>
      list.map((s) => (s.id === activeSessionId ? withReadMark(s) : s));
    setSessions(patch);
    setPinnedSessions(patch);
    setScheduleGroupSessions(patch);
    setHeartbeatGroupSessions(patch);
    setExtensionSessions(patch);
    markSessionRead(activeSessionId).catch(() => {});
  }, [activeSessionId]);

  const markActiveRead = (list: SessionInfo[]) => {
    const id = activeSessionIdRef.current;
    if (!id) return;
    if (list.some((s) => s.id === id && hasUnread(s))) {
      markSessionRead(id).catch(() => {});
      const patch = (prev: SessionInfo[]) =>
        prev.map((s) => (s.id === id ? withReadMark(s) : s));
      setSessions(patch);
      setPinnedSessions(patch);
      setScheduleGroupSessions(patch);
      setHeartbeatGroupSessions(patch);
      setExtensionSessions(patch);
    }
  };

  // 主列表请求已 hide 心跳/定时（否则高频心跳会话会挤爆前 50，把普通会话顶出去）；
  // 定时分组走 category，心跳走旧版前缀，独立拉取互不影响。
  // 专属定时菜单的会话即使置顶，也不混入普通置顶区。
  const normalPinnedSessions = pinnedSessions.filter((s) => !isScheduledSession(s));
  const pinnedIds = new Set(normalPinnedSessions.map((s) => s.id));
  const normalSessions = sessions.filter((s) => !s.title.startsWith("✅") && !isScheduledSession(s) && !s.title.startsWith("[心跳]") && s.source !== "browser-extension" && !pinnedIds.has(s.id));
  const scheduleSessions = scheduleGroupSessions;
  const heartbeatSessions = heartbeatGroupSessions;
  const scheduleUnreadCount = scheduleSessions.filter(
    (s) => s.updated_at > lastSeenSchedule
  ).length;

  // 侧栏所属「区块」（chat/sessions vs 其它页面）。用它而不是完整 pathname：
  // 点会话只改 /chat/<id> 的 id，不该触发侧栏重新拉数据——否则每点一次会话都要
  // 多发 6 个请求（主列表 + 定时/心跳/插件/置顶四组 + schedules），与刚点开的大
  // 响应抢带宽，正是「点了半天才进去」的元凶之一。
  const sidebarSection = pathname.startsWith("/chat") || pathname === "/sessions" ? "chat" : "other";

  // Re-fetch sessions when search or section changes
  useEffect(() => {
    const q = sessionSearch.trim();
    const timer = setTimeout(() => {
      setSearchLoading(true);
      fetchSessions(50, 0, q || undefined, undefined, undefined, true, true, undefined, undefined, true)
        .then(setSessions)
        .catch(() => {})
        .finally(() => setSearchLoading(false));
    }, 300);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionSearch, sidebarSection]);

  // 定时/心跳/浏览器插件三个分组：各拉前 5 条，30s 低频轮询（不参与 3s 主 poll）
  // fetchGroups 提为组件级函数：handleToggleDone 取消完成时需要立即 refetch——
  // 标记完成时分组里该会话已被移除，undo 的本地 patch 匹配不到 id 加不回来，
  // 不 refetch 就要等 30s 轮询才回到视野（正是本 PR 要消灭的体验）。
  const fetchGroups = () => {
    fetchSessions(5, 0, undefined, undefined, undefined, false, false, undefined, undefined, undefined, "scheduled")
      .then((l) => { setScheduleGroupSessions(l); markActiveRead(l); })
      .catch(() => {});
    fetchSessions(5, 0, undefined, undefined, undefined, false, false, "[心跳]")
      .then((l) => { setHeartbeatGroupSessions(l); markActiveRead(l); })
      .catch(() => {});
    fetchSessions(5, 0, undefined, "browser-extension")
      .then((l) => {
        // 标记完成（✅ 前缀）的插件会话从分组隐藏；分组按 source 拉取，服务端过滤不了标题
        setExtensionSessions(l.filter((s) => !s.title.startsWith("✅")));
        markActiveRead(l);
      })
      .catch(() => {});
    fetchPinnedSessions()
      .then((l) => { setPinnedSessions(l); markActiveRead(l); })
      .catch(() => {});
  };
  useEffect(() => {
    fetchGroups();
    let timer: ReturnType<typeof setInterval> | null = null;
    const start = () => { if (!timer) timer = setInterval(() => { if (!document.hidden) fetchGroups(); }, 30000); };
    const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
    const onVis = () => { document.hidden ? stop() : start(); };
    start();
    document.addEventListener("visibilitychange", onVis);
    return () => { stop(); document.removeEventListener("visibilitychange", onVis); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sidebarSection]);

  useEffect(() => {
    fetchSchedules().then(setSchedules).catch(() => {});
  }, [sidebarSection]);

  // 本地服务存活状态：单例轮询 /api/health（同时拿 version），与 ChatHeader 共享
  const health = useServerHealth();
  // 会话 / 导航列表的滚动条：未滚动时隐藏，滚动时显示（见 @ethan/shared/lib/scrollbar-autohide.ts）
  const listScrollRef = useScrollbarAutoHide<HTMLDivElement>();
  // 轮询 effect 依赖数组刻意不含 health（否则每次状态变化都重建定时器），
  // 用 ref 读取最新状态即可。
  const healthRef = useRef(health);
  healthRef.current = health;

  // 左上角版本号：优先用 Tauri 应用自身版本（来自 tauri.conf.json，与 release tag 同步），
  // 后端版本（health.version）保留给 server-status-badge 的 hover 诊断用。
  // 非 Tauri 环境（如 web dev）getVersion 会 reject，fallback 到后端版本。
  const [appVersion, setAppVersion] = useState<string | null>(null);
  useEffect(() => {
    getTauriAppVersion().then(setAppVersion).catch(() => {});
  }, []);
  const displayVersion = appVersion ?? health.version;

  // 获取对话模式表（挂载时一次），用于左栏会话的模式标识
  useEffect(() => {
    fetchModes().then(setModes).catch(() => {});
  }, []);

  // Poll every 3s — skip if user is actively searching or page is hidden
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | null = null;
    const poll = async () => {
      if (sessionSearch.trim() || document.hidden) return;
      // 服务不可用时不轮询：3s 一次的死连接请求会不断堆积，
      // 和用户点击会话后那次详情请求抢同一条半死链路，越等越慢。
      // health 已由单例轮询探活，恢复后这里自然继续。
      if (healthRef.current.status === "down") return;
      try {
        const data = await fetchPoll(true, true);
        const incoming = data.sessions as SessionInfo[];
        setSessions(prev => {
          const changed = incoming.length !== prev.length ||
            incoming.some((s, i) => s.updated_at !== prev[i]?.updated_at || s.title !== prev[i]?.title || isScheduledSession(s) !== isScheduledSession(prev[i] ?? {}));
          return changed ? incoming : prev;
        });
        markActiveRead(incoming);
        if (data.active_sessions) {
          // 只在集合内容真的变了才换新 Set：否则每 3s 一次无条件换引用，
          // 会让整个侧栏会话列表跟着重渲染一遍（activeSessions 参与每行渲染）。
          setActiveSessions(prev => {
            const next = new Set<string>(data.active_sessions);
            if (prev.size === next.size && [...next].every(id => prev.has(id))) return prev;
            return next;
          });
        }
      } catch {}
    };
    const start = () => { if (!timer) timer = setInterval(poll, 3000); };
    const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
    const onVisibility = () => { document.hidden ? stop() : start(); };
    start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => { stop(); document.removeEventListener("visibilitychange", onVisibility); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionSearch]);

  const handleNewSession = () => {
    // 走 /chat/new 虚拟路由（而不是 "/chat"）：必须是和当前 location 不同的路径，
    // 否则「已经在一个会话里再点 +」时 navigate 到同一处会变成空操作。
    navigate("/chat/new");
  };

  // 点击会话行后收起移动端抽屉：即使不跳转（正在重命名标题 / 已经是当前会话），
  // 用户点了这一行就说明想离开抽屉回到主区。
  const handleSelectSession = (id: string) => {
    if (editingSessionId !== id) {
      setLoadingSessionId(id);
      navigate(`/chat/${id}`);
    }
    if (window.innerWidth < 768) setSidebarOpen(false);
  };

  const handleDeleteSession = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setConfirmState({ open: true, id });
  };

  const doDeleteSession = async () => {
    const id = confirmState.id;
    setConfirmState({ open: false, id: "" });
    await deleteSession(id);
    setSessions((prev) => prev.filter((s) => s.id !== id));
    if (activeSessionId === id) {
      navigate("/chat");
    }
  };

  const startEdit = (id: string, title: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setEditingSessionId(id);
    setEditingTitle(title);
  };

  const commitRename = async (id: string) => {
    const title = editingTitle.trim();
    if (title) {
      await renameSession(id, title);
      setSessions((prev) =>
        prev.map((s) => (s.id === id ? { ...s, title } : s))
      );
    }
    setEditingSessionId(null);
  };

  const cancelEdit = () => setEditingSessionId(null);

  const handleRegenTitle = async (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setRegeneratingId(id);
    const newTitle = await regenSessionTitle(id);
    setRegeneratingId(null);
    if (newTitle) {
      setSessions((prev) =>
        prev.map((s) => (s.id === id ? { ...s, title: newTitle } : s))
      );
    } else {
      alert("标题重新生成失败");
    }
  };

  const handleTogglePin = async (id: string, isPinned: boolean, e: React.MouseEvent) => {
    e.stopPropagation();
    if (isPinned) {
      await unpinSession(id);
      setPinnedSessions((prev) => prev.filter((s) => s.id !== id));
      // 同步 sessions 中该会话的 pinned_at：否则 renderSession 仍按
      // pinned_at > 0 显示实心 Pin 图标，直到 30s 轮询刷新才恢复
      setSessions((prev) =>
        prev.map((s) => (s.id === id ? { ...s, pinned_at: 0 } : s))
      );
    } else {
      await pinSession(id);
      fetchPinnedSessions().then(setPinnedSessions).catch(() => {});
    }
  };

  // 完成/取消完成：在标题前加/去 ✅ 前缀（复用 rename 接口改 title）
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
    const patch = (list: SessionInfo[]) =>
      list.map((s) => (s.id === id ? { ...s, title: newTitle } : s));
    setSessions(patch);
    setPinnedSessions(patch);
    // 定时/心跳/浏览器插件分组也走 renderSession，但状态各自独立：
    // 必须同步 patch，否则点「完成」后分组内毫无变化（要等 30s 轮询）。
    // 标记完成后立即从分组移除（与服务端定时分类/心跳前缀的完成过滤一致；
    // 插件分组按 source 拉取，前缀过滤不了，靠本地 filter 兜底）。
    const patchGroup = (list: SessionInfo[]) =>
      newTitle.startsWith("✅") ? list.filter((s) => s.id !== id) : patch(list);
    setScheduleGroupSessions(patchGroup);
    setHeartbeatGroupSessions(patchGroup);
    setExtensionSessions(patchGroup);
    // undo（去掉 ✅）：会话可能已被移出分组，本地 patch 匹配不到 id 加不回来，
    // 直接 refetch 分组让它立即回到视野。
    if (!newTitle.startsWith("✅")) {
      fetchGroups();
    }
  };

  const renderSession = (s: SessionInfo) => (
    <div
      key={s.id}
      // 行本身可聚焦：行内操作区默认 display:none（只在 hover 出现），
      // 不给行一个 Tab 停靠点，键盘用户永远到不了行内的完成/更多/置顶按钮。
      // role=group 而非 button：行内嵌套着真正的 button，避免交互角色嵌套。
      tabIndex={0}
      role="group"
      aria-label={`会话：${s.title}（按 Enter 打开）`}
      className={`group flex flex-col px-3 py-2 rounded-lg cursor-pointer text-sm transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/60 ${
        activeSessionId === s.id
          ? "bg-sidebar-accent text-sidebar-accent-foreground"
          : loadingSessionId === s.id
            ? "bg-sidebar-accent/50 animate-pulse"
            : "hover:bg-muted"
      }`}
      onClick={() => handleSelectSession(s.id)}
      onKeyDown={(e) => {
        // 焦点在嵌套按钮上时按键由按钮自己处理，避免一次 Enter 同时
        // 触发按钮动作（如标记完成）和行打开会话。
        if (e.target !== e.currentTarget) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleSelectSession(s.id);
        }
      }}
    >
      <div className="flex items-center gap-2">
        {/* Loading indicator for active sessions */}
        {activeSessions.has(s.id) && (
          <Loader2 className="h-3 w-3 shrink-0 animate-spin text-primary" />
        )}
        {/* 对话模式标识：hover 时变为 pin 图标（可点击置顶/取消置顶） */}
        {editingSessionId !== s.id && (() => {
          const m = s.mode ? modes.find((x) => x.key === s.mode) : null;
          const isPinned = !!(s.pinned_at && s.pinned_at > 0) || pinnedSessions.some((p) => p.id === s.id);
          const modeIcon = m ? (
            <span title={m.label} className="shrink-0 text-xs">{m.icon}</span>
          ) : (
            <span title="工作助手模式" className="shrink-0 text-xs opacity-60">🛠️</span>
          );
          return (
            // 图标槽固定 24×24，常态（emoji/Pin）与 hover（置顶 Button）两层绝对定位叠加：
            // 仅切换可见性，不改变文档流宽度，hover 时标题不会被挤动。
            <span className="shrink-0 relative flex h-6 w-6 items-center justify-center">
              <span className="absolute inset-0 flex items-center justify-center group-hover:hidden group-focus-within:hidden [@media(hover:none)]:hidden">
                {isPinned ? <Pin className="h-3.5 w-3.5 text-primary fill-primary" /> : modeIcon}
              </span>
              <Button
                variant="ghost"
                size="icon-xs"
                className="absolute inset-0 hidden h-6 w-6 shrink-0 rounded p-0 text-muted-foreground hover:bg-transparent hover:text-primary group-hover:block group-focus-within:block [@media(hover:none)]:block"
                onClick={(e) => handleTogglePin(s.id, isPinned, e)}
                title={isPinned ? "取消置顶" : "置顶"}
                aria-label={isPinned ? "取消置顶" : "置顶"}
              >
                {isPinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
              </Button>
            </span>
          );
        })()}
        {editingSessionId === s.id ? (
          <Input
            autoFocus
            value={editingTitle}
            onChange={(e) => setEditingTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") commitRename(s.id);
              if (e.key === "Escape") cancelEdit();
            }}
            onClick={(e) => e.stopPropagation()}
            className="h-auto flex-1 bg-transparent outline-none border-b border-primary"
          />
        ) : (
          <>
            <span
              className="truncate flex-1 font-medium"
              dangerouslySetInnerHTML={{
                __html: sessionSearch
                  ? scheduledSessionTitle(s.title).replace(
                      new RegExp(sessionSearch, "gi"),
                      (match) =>
                        `<span class="bg-yellow-500/30 text-yellow-500 rounded px-0.5">${match}</span>`
                    )
                  : scheduledSessionTitle(s.title),
              }}
            />
            {hasUnread(s) && s.id !== activeSessionId && <UnreadDot />}
          </>
        )}
        {editingSessionId === s.id ? (
          <div className="flex gap-1 shrink-0">
            <Button
              variant="ghost"
              size="icon-xs"
              onClick={(e) => {
                e.stopPropagation();
                commitRename(s.id);
              }}
              className="size-4 rounded p-0 text-primary hover:bg-transparent hover:text-primary hover:opacity-70"
            >
              <Check className="h-3 w-3" />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              onClick={(e) => {
                e.stopPropagation();
                cancelEdit();
              }}
              className="size-4 rounded p-0 text-muted-foreground hover:bg-transparent hover:text-muted-foreground hover:opacity-70"
            >
              <X className="h-3 w-3" />
            </Button>
          </div>
        ) : (
          // 操作区常态 invisible 占位（保留原宽度），hover/focus 只切 visibility：
          // 不再 display:none→flex 切换，hover 前后标题宽度不变。
          // 无 hover 能力（触屏）设备上常显，否则手机永远点不到完成/更多。
          <div
            className={`shrink-0 items-center gap-0.5 flex ${
              openMenuId === s.id ? "" : "invisible group-hover:visible group-focus-within:visible [@media(hover:none)]:visible"
            }`}
          >
            <Tooltip>
              <TooltipTrigger
                render={
                  <Button
                    variant="ghost"
                    size="icon"
                    className="h-5 w-5"
                    onClick={(e) => handleToggleDone(s.id, s.title, e)}
                  />
                }
              >
                <CircleCheck className={`h-3 w-3 ${s.title.startsWith("✅") ? "text-primary" : "text-muted-foreground"}`} />
              </TooltipTrigger>
              <TooltipContent side="bottom" className="max-w-52 flex-col items-start gap-0.5 text-left">
                <span className="font-medium">{s.title.startsWith("✅") ? "取消完成标记" : "标记完成"}</span>
                <span className="opacity-80">仅标识标题，会话仍可继续聊</span>
              </TooltipContent>
            </Tooltip>
            <DropdownMenu
              open={openMenuId === s.id}
              onOpenChange={(o) => setOpenMenuId(o ? s.id : null)}
            >
              <DropdownMenuTrigger
                className="shrink-0 w-5 h-5 flex items-center justify-center rounded hover:bg-muted transition-colors text-muted-foreground"
                title="更多操作"
                onClick={(e) => e.stopPropagation()}
              >
                <Ellipsis className="h-3 w-3" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
                <DropdownMenuItem onClick={(e) => handleRegenTitle(s.id, e)}>
                  <RefreshCw className={`h-3 w-3 ${regeneratingId === s.id ? "animate-spin" : ""}`} />
                  更新标题
                </DropdownMenuItem>
                <DropdownMenuItem onClick={(e) => startEdit(s.id, s.title, e)}>
                  <Pencil className="h-3 w-3" />
                  重命名
                </DropdownMenuItem>
                <DropdownMenuItem variant="destructive" onClick={(e) => handleDeleteSession(s.id, e)}>
                  <Trash2 className="h-3 w-3" />
                  删除
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
      </div>
      {sessionSearch && s.snippet && (
        <div
          className="mt-1 text-muted-foreground line-clamp-2 leading-relaxed"
          dangerouslySetInnerHTML={{
            __html: s.snippet.replace(
              new RegExp(sessionSearch, "gi"),
              (match) =>
                `<span class="bg-yellow-500/30 text-yellow-500 rounded px-0.5">${match}</span>`
            ),
          }}
        />
      )}
    </div>
  );

  return (
    <TooltipProvider delay={0}>
    <ConfirmDialog
      open={confirmState.open}
      title="删除对话"
      description="确定要删除这个对话吗？此操作无法撤销。"
      confirmLabel="删除"
      onConfirm={doDeleteSession}
      onCancel={() => setConfirmState({ open: false, id: "" })}
    />
    {/* border-r：与 Web 端一致，侧栏和对话区之间保留 1px 主题竖线，
        由 HeaderFillet 圆弧盘在转角对接、圆弧以下接续。 */}
    <aside className="w-full h-full min-h-0 border-r border-border flex flex-col bg-sidebar text-sidebar-foreground">
      {/* 顶部标题行与对话区顶栏同高（h-16）；pt-[28px] 为 macOS 透明标题栏拖拽区，不可去掉 */}
      <div className="@container pl-4 pr-3 pt-[28px] h-16 shrink-0 flex items-center justify-between gap-2" data-tauri-drag-region>
        <h1
          className="text-lg font-semibold flex items-center gap-2 cursor-pointer hover:opacity-80 transition-opacity min-w-0 flex-1"
          role="button"
          onClick={() => { navigate("/chat"); if (window.innerWidth < 768) setSidebarOpen(false); }}
        >
          <img src={`${''}/logo-sidebar.png`} alt={health.agent_name || "Ethan"} className="rounded-full shrink-0 h-8 w-8" />
          <span className="min-w-0 truncate">{health.agent_name || "Ethan"}</span>
          {displayVersion && (
            <span
              className="hidden @[208px]:inline text-[9px] font-mono text-muted-foreground/60 bg-muted border border-border/60 rounded-full px-1.5 py-0.5 leading-none shrink-0"
              title={`ethan-agent v${displayVersion}`}
            >
              v{displayVersion}
            </span>
          )}
        </h1>
        {/* 「新建」：按整行 64px 居中（与右侧对话标题同一视觉中线），而不是跟着
            pt-[28px] 之后的 28~64 内容区居中——那样会比右侧标题低 14.5px，且底边
            正好压在下方搜索框上沿（间距 0）。用 -mt-[28px] 抵消顶部 padding 把它
            提回整行中线；仍留在文档流内（不用绝对定位），窄侧栏下才会继续给
            左侧标题占位、不会盖到它上面。 */}
        <Button
          variant="default"
          size="sm"
          className="-mt-[28px] h-9 gap-1 px-3 text-xs font-medium shadow-sm shrink-0"
          onClick={() => { handleNewSession(); if (window.innerWidth < 768) setSidebarOpen(false); }}
          title="新建"
          aria-label="新建"
        >
          <Plus className="size-3.5" />
          <span>新建</span>
        </Button>
      </div>

      {/* Search + All Sessions：固定在列表滚动区之外，顶部紧贴 h-16 标题行，
          搜索框上沿与对话区顶轨对齐；同时避免焦点环被滚动容器上缘裁切。
          水平 padding 合并原容器 p-2 与本行 pl-2/pr-1，保持原有 x 坐标。 */}
      <div className="pl-4 pr-3 pt-0 pb-2 flex items-center gap-2 shrink-0">
        <Button
          variant="ghost"
          size="icon"
          className={`h-9 w-9 shrink-0 ${
            pathname === "/sessions"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-muted-foreground hover:text-foreground"
          }`}
          onClick={() => goTo("/sessions")}
          title="全部对话 (All Sessions)"
          aria-label="全部对话"
        >
          <Home className="h-4 w-4" />
        </Button>
        <div className="relative flex-1 min-w-0">
          <Search
            className={`absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 ${
              searchLoading
                ? "text-primary animate-pulse"
                : "text-muted-foreground"
            }`}
          />
          <Input
            placeholder="搜索历史..."
            value={sessionSearch}
            onChange={(e) => setSessionSearch(e.target.value)}
            className="h-9 pl-9 text-sm bg-background"
          />
        </div>
      </div>

      <div
        ref={listScrollRef}
        data-scrollbar-autohide
        className="min-h-0 flex-1 p-2 pt-0 flex flex-col gap-2 overflow-y-auto overscroll-contain"
      >
        <div className="flex flex-col">
          {/* Session list */}
          <div className="pr-1 flex flex-col gap-1">
            {!sessionSearch && (
              <>
                {normalPinnedSessions.length > 0 && (
                  <>
                    <div
                      className="flex items-center justify-between mt-1 rounded-md cursor-pointer h-7 px-2 text-muted-foreground/70 hover:text-foreground/90 transition-colors"
                      onClick={() => setPinnedExpanded(prev => {
                        const next = !prev;
                        try { localStorage.setItem("ethan_sidebar_pinned_expanded", next ? "1" : "0"); } catch {}
                        return next;
                      })}
                    >
                      <span className="text-[11px] font-medium tracking-wide flex items-center gap-1">
                        <Pin className="h-3 w-3" />置顶
                      </span>
                      <span className="text-[9px] opacity-70">{pinnedExpanded ? "▼" : "▶"}</span>
                    </div>
                    {pinnedExpanded && normalPinnedSessions.map(renderSession)}
                  </>
                )}
                <div
                  className="flex items-center justify-between mt-2 rounded-md cursor-pointer h-7 px-2 text-[11px] font-medium tracking-wide text-muted-foreground/70 hover:text-foreground/90 transition-colors"
                  onClick={() => setNormalExpanded(!normalExpanded)}
                >
                  <span>最新对话</span>
                  <span className="flex items-center gap-1 shrink-0">
                    <Button
                      variant="ghost"
                      size="xs"
                      className="h-auto rounded px-1 py-0 text-[10px] font-normal text-muted-foreground/60 hover:bg-transparent hover:text-primary"
                      onClick={(e) => { e.stopPropagation(); openAllSessions(); }}
                      title="查看全部对话"
                    >全部</Button>
                    <span className="text-[9px] opacity-70">{normalExpanded ? "▼" : "▶"}</span>
                  </span>
                </div>
                {normalExpanded && normalSessions.slice(0, 5).map(renderSession)}

                {extensionSessions.length > 0 && (
                  <>
                    <div
                      className="flex items-center justify-between mt-2 rounded-md cursor-pointer h-7 px-2 text-[11px] font-medium tracking-wide text-muted-foreground/70 hover:text-foreground/90 transition-colors"
                      onClick={() => setExtensionExpanded(prev => {
                        const next = !prev;
                        try { localStorage.setItem("ethan_sidebar_extension_expanded", next ? "1" : "0"); } catch {}
                        return next;
                      })}
                    >
                      <span>浏览器插件</span>
                      <span className="flex items-center gap-1 shrink-0">
                        <Button
                      variant="ghost"
                      size="xs"
                      className="h-auto rounded px-1 py-0 text-[10px] font-normal text-muted-foreground/60 hover:bg-transparent hover:text-primary"
                      onClick={(e) => { e.stopPropagation(); openAllSessions({ source: "browser-extension" }); }}
                      title="查看浏览器插件全部对话"
                    >全部</Button>
                        <span className="text-[9px] opacity-70">{extensionExpanded ? "▼" : "▶"}</span>
                      </span>
                    </div>
                    {extensionExpanded && extensionSessions.slice(0, 5).map(renderSession)}
                  </>
                )}

                <div
                  className="flex items-center justify-between mt-2 rounded-md cursor-pointer h-7 px-2 text-[11px] font-medium tracking-wide text-muted-foreground/70 hover:text-foreground/90 transition-colors"
                  onClick={() => {
                    setScheduleExpanded(prev => {
                      const next = !prev;
                      try { localStorage.setItem("ethan_sidebar_schedule_expanded", next ? "1" : "0"); } catch {}
                      return next;
                    });
                    if (!scheduleExpanded && scheduleSessions.length > 0) {
                      const maxUpdated = Math.max(
                        ...scheduleSessions.map((s) => s.updated_at)
                      );
                      if (maxUpdated > lastSeenSchedule) {
                        setLastSeenSchedule(maxUpdated);
                        localStorage.setItem(
                          "ethan_last_seen_schedule",
                          String(maxUpdated)
                        );
                      }
                    }
                  }}
                >
                  <span className="flex items-center gap-1">
                    定时任务(对话)
                    {scheduleUnreadCount > 0 && !scheduleExpanded && (
                      <span className="bg-red-500 text-white text-[9px] px-1.5 py-0.2 rounded-full">
                        {scheduleUnreadCount}
                      </span>
                    )}
                  </span>
                  <span className="flex items-center gap-1 shrink-0">
                    <Button
                      variant="ghost"
                      size="xs"
                      className="h-auto rounded px-1 py-0 text-[10px] font-normal text-muted-foreground/60 hover:bg-transparent hover:text-primary"
                      onClick={(e) => { e.stopPropagation(); openAllSessions({ category: "scheduled" }); }}
                      title="查看定时任务全部对话"
                    >全部</Button>
                    <span className="text-[9px] opacity-70">{scheduleExpanded ? "▼" : "▶"}</span>
                  </span>
                </div>
                {scheduleExpanded &&
                  scheduleSessions.slice(0, 5).map(renderSession)}

                <div
                  className="flex items-center justify-between mt-2 rounded-md cursor-pointer h-7 px-2 text-[11px] font-medium tracking-wide text-muted-foreground/70 hover:text-foreground/90 transition-colors"
                  onClick={() => setHeartbeatExpanded(prev => {
                    const next = !prev;
                    try { localStorage.setItem("ethan_sidebar_heartbeat_expanded", next ? "1" : "0"); } catch {}
                    return next;
                  })}
                >
                  <span>心跳(对话)</span>
                  <span className="flex items-center gap-1 shrink-0">
                    <Button
                      variant="ghost"
                      size="xs"
                      className="h-auto rounded px-1 py-0 text-[10px] font-normal text-muted-foreground/60 hover:bg-transparent hover:text-primary"
                      onClick={(e) => { e.stopPropagation(); openAllSessions({ category: "heartbeat" }); }}
                      title="查看心跳任务全部对话"
                    >全部</Button>
                    <span className="text-[9px] opacity-70">{heartbeatExpanded ? "▼" : "▶"}</span>
                  </span>
                </div>
                {heartbeatExpanded &&
                  heartbeatSessions.slice(0, 5).map(renderSession)}
              </>
            )}
            {sessionSearch && sessions.map(renderSession)}
          </div>
        </div>

        <Separator className="my-2 shrink-0 opacity-40" />

        {/* Other nav items */}
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/memory"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/memory")}
        >
          <Database className="h-4 w-4 mr-2" /> 记忆 (Memory)
        </Button>
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/documents"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/documents")}
        >
          <FileText className="h-4 w-4 mr-2" /> 文档 (Documents)
        </Button>
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/knowledge"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/knowledge")}
        >
          <Book className="h-4 w-4 mr-2" /> 知识库 (Knowledge)
        </Button>
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/skills"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/skills")}
        >
          <Wrench className="h-4 w-4 mr-2" /> 技能 (Skills)
        </Button>
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/schedule"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/schedule")}
        >
          <Clock className="h-4 w-4 mr-2" /> 定时任务 (Schedule)
        </Button>
        <Button
          variant="ghost"
          className={`w-full justify-start h-9 px-3 ${
            pathname === "/agenda"
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-foreground/80 hover:text-foreground"
          }`}
          onClick={() => goTo("/agenda")}
        >
          <CalendarDays className="h-4 w-4 mr-2" /> 日程 (Agenda)
        </Button>
        <Button
          variant="ghost"
          className="w-full justify-start h-9 px-3 text-foreground/80 hover:text-foreground"
          onClick={() => openExternal("https://llm011.github.io/ethan-agent/")}
        >
          <BookOpen className="h-4 w-4 mr-2" /> 使用手册 (Docs)
        </Button>
      </div>

      {/* Bottom: Server Switcher + Settings */}
      <div className="shrink-0 p-2 border-t border-border flex items-center justify-between gap-1">
        <ServerSwitcher
          fallbackUrl={getServerUrl()}
          fallbackToken={getAuthToken()}
          status={useServerHealth().status}
          onSwitched={async () => {
            try {
              const { relaunch } = await import("@tauri-apps/plugin-process");
              await relaunch();
            } catch {
              window.location.reload();
            }
          }}
        />
        <Button
          variant="ghost"
          size="icon"
          className={`h-8 w-8 ${
            pathname.startsWith("/settings")
              ? "bg-sidebar-accent text-sidebar-accent-foreground"
              : "text-muted-foreground hover:text-foreground"
          }`}
          title="设置 (Settings)"
          aria-label="设置 (Settings)"
          onClick={() => goTo("/settings")}
        >
          <Settings className="h-4 w-4" />
        </Button>
      </div>
    </aside>
    </TooltipProvider>
  );
}
