import { useState, useRef, useEffect, useCallback } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { type ModeEntry, type ModelEntry, setAutoConsent as setAutoConsentApi, type Annotation } from "@/lib/api";

import { fetchBackgroundTasks, type BackgroundTask } from "@/lib/api-misc";

import { useLiveSessions } from "@/components/chat/use-live-sessions";

import type { Message, Usage, Quote } from "@ethan/shared/chat/types";

import { type ConsentRequest } from "@ethan/shared/components/consent-dialog";

import { type CleanupConfirmRequest } from "@ethan/shared/chat/cleanup-confirm-card";
import { type AskUserRequest } from "@ethan/shared/chat/ask-user-card";
import { type WaitForUserRequest } from "@ethan/shared/chat/wait-for-user-card";

import { useInputStore } from "@/components/chat/use-input-store";
import { usePreview } from "@/components/preview-panel/preview-context";
import { getStoredPanelSize, storePanelSize } from "@/components/preview-panel/preview-panel";

export function useChatState(initialSessionId?: string) {
  const navigate = useNavigate();
  const pathname = useLocation().pathname;
  const [messages, setMessages] = useState<Message[]>([]);
  const messagesRef = useRef<Message[]>(messages);
  messagesRef.current = messages;
  const [streaming, setStreaming] = useState(false);
  // ── 消息分页 ──
  // 长会话（最多 953 条 / 11MB）一次全量拉会卡好几秒，所以首屏只取最近一页，
  // 上滚时再按 before 往回想。hasOlder=false 表示已经翻到会话开头。
  const [hasOlder, setHasOlder] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  // 正在翻页的会话 id：请求返回时若会话已经切走，就丢弃结果，
  // 否则会出现"A 会话的旧消息被塞进 B 会话"的串台。
  const olderReqSessionRef = useRef<string | null>(null);
  const streamingRef = useRef(false);
  // 唯一的写入点：必须同时更新 ref 和 state，两者永不脱节。
  // 历史上这里有过裸 setStreaming（发送主路径 / 自动续跑 / 切会话重置 /
  // handleCommand 入参），ref 停在旧值，`if (streamingRef.current) return;`
  // 那道守卫就会永久拦截后续发送，且完全静默。
  // 不要改成「在 render 里比对 state 与 ref 再纠正」——那只是用另一个真相源
  // 掩盖漏调用，漏改会被静默兜住，反而更难发现。
  const _setStreaming = (v: boolean) => { streamingRef.current = v; setStreaming(v); };
  // 后台任务条：展示本进程内运行中/刚完成的后台任务（其会话不在侧边栏列表里）
  const [bgTasks, setBgTasks] = useState<BackgroundTask[]>([]);
  const [bgPolling, setBgPolling] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [activeSession, setActiveSession] = useState<string | null>(null);
  const [sessionTitle, setSessionTitle] = useState("");
  // 外部内核自己的 session id（DSH/Claude），随 done 下发、随会话详情持久化
  const [kernelSessionId, setKernelSessionId] = useState("");
  const [kernelKind, setKernelKind] = useState("");
  const [sessionSource, setSessionSource] = useState("web");
  const [sessionIsScheduled, setSessionIsScheduled] = useState(false);
  const [sessionPinnedAt, setSessionPinnedAt] = useState(0);
  const pinTogglingRef = useRef(false); // pin 切换 in-flight 标记，防快速双击竞态
  const [sessionUsage, setSessionUsage] = useState<Usage>({ input: 0, output: 0, cache: 0 });
  const [models, setModels] = useState<ModelEntry[]>([]);
  const [selectedModel, setSelectedModel] = useState("");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [schedules, setSchedules] = useState<any[]>([]);
  const [showOnboarding, setShowOnboarding] = useState(false);
  const [consentRequest, setConsentRequest] = useState<ConsentRequest | null>(null);
  // 授权卡片已失效（迟到响应：请求已被后端超时清理）。新请求到达或卡片清空时复位。
  const [consentExpired, setConsentExpired] = useState(false);
  useEffect(() => { setConsentExpired(false); }, [consentRequest]);

  // 后台任务条：运行中 5s 轮询，空闲时降到 30s 心跳（ethan 无 WS 推送，轮询兜底）。
  // 不能「无运行中任务就彻底停表」——那样新发起的后台任务不会自动浮现。
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | null = null;
    let stopped = false;

    const schedule = (ms: number) => {
      if (stopped) return;
      if (timer) clearInterval(timer);
      timer = setInterval(async () => {
        try {
          const list = await fetchBackgroundTasks();
          if (stopped) return;
          setBgTasks(list);
          schedule(list.some(t => t.status === "running") ? 5000 : 30000);
        } catch {
          schedule(30000); // 出错退避
        }
      }, ms);
    };

    fetchBackgroundTasks()
      .then(list => { if (!stopped) { setBgTasks(list); schedule(list.some(t => t.status === "running") ? 5000 : 30000); } })
      .catch(() => schedule(30000));

    return () => { stopped = true; if (timer) clearInterval(timer); };
  }, []);
  const [cleanupConfirm, setCleanupConfirm] = useState<CleanupConfirmRequest | null>(null);
  const [askUserRequest, setAskUserRequest] = useState<AskUserRequest | null>(null);
  const [waitforUserRequest, setWaitForUserRequest] = useState<WaitForUserRequest | null>(null);
  const [mode, setMode] = useState<string>("");
  // 超级权限：开启后自动批准所有工具授权，任务中途不弹窗。持久化到 localStorage。
  const [autoConsent, setAutoConsent] = useState<boolean>(() => {
    try { return localStorage.getItem("ethan:auto-consent") === "1"; } catch { return false; }
  });
  const handleAutoConsentChange = useCallback((v: boolean) => {
    setAutoConsent(v);
    try { localStorage.setItem("ethan:auto-consent", v ? "1" : "0"); } catch {}
    // 运行中切换：改的是**正在跑的那个 run** 的 ConsentProvider，下一次工具调用即生效。
    // 没有活跃 run 时后端返回 applied=false，不改任何东西 —— 下一次发消息的请求体
    // 会带上 auto_consent，行为依然正确。失败静默（只是提前生效的优化，不打断用户）。
    if (activeSession) setAutoConsentApi(activeSession, v).catch(() => {});
  }, [activeSession]);
  const [loadingSession, setLoadingSession] = useState(false);
  const [modes, setModes] = useState<ModeEntry[]>([]);

  const [annotationsByMessage, setAnnotationsByMessage] = useState<Record<number, Annotation[]>>({});
  const [readingMessage, setReadingMessage] = useState<Message | null>(null);
  const [shareMessage, setShareMessage] = useState<Message | null>(null);
  const [shareDefaultKey, setShareDefaultKey] = useState<string | null>(null);

  const streamAbortRef = useRef<AbortController | null>(null);

  // handleRefreshSession 的串行化链：指向「最近一次刷新的 promise」，见其定义处。
  const refreshChainRef = useRef<Promise<void> | null>(null);

  // 「这个会话正在被别的写入路径接管」的标记（会话加载 / 流式续接）。
  //
  // 静默刷新（3s idle-refresh、占位条 5s 轮询）只看 `streaming`，但那面旗在这两段
  // 里并不可靠：`streaming` 要到 `detail.active_run` 分支才置 true，而会话加载的
  // 整个前半程（拉页 + 渲染 + 等 /stream 首包）都是 false。窗口里插进来一次刷新，
  // 就会和加载路径**交错替换同一个消息列表** —— 两条路径各自按内容对账，占位气泡
  // 与后端空进度行同 key 互顶，正是「同一条回复两个气泡」的温床。
  //
  // 用 ref 而不是 state：它是纯写入侧的互斥标记，不该触发渲染；存会话 id 是为了
  // 「A 的加载还没完就切到 B」时不误挡 B 的刷新。
  const sessionLoadRef = useRef<string | null>(null);
  // 上一次真正拿到独占权的会话 id：effect 重跑时用它判断「那次加载的标记还算不算自己的」。
  // 和 sessionLoadRef 一起构成一个对称的借还：effect 开头归还上一次、走到真正加载时再借本次。
  const lastLoadedSessionRef = useRef<string | null>(null);

  // 订阅「后台有会话变了」的信号（定时任务 / 别的窗口 / CLI / 渠道都可能改当前这条会话）。
  // 挂在这里而不是挂在某个子组件上：刷新要同时更新消息、标题、用量和标注，这些都是
  // ChatView 自己的状态。事件消费见下面那个 useEffect。
  // 服务端「正在产出」的会话集合（含别的端/渠道/定时任务发起的）：供停止按钮用。
  // 其它端发起的任务在本端没有 SSE，本地 streaming 为 false，但要能停止。
  const { serverActiveSessions, authoritativeActivePoll } = useLiveSessions();

  // 当前**正在显示**的会话 id（实时）。
  //
  // 两个来源，取「最新」的一个：
  //  - 路由（initialSessionId）：用户点了侧边栏/深链切换会话时，这是权威值；
  //  - 发送时显式指派（见 handleSend 里的 displayedSessionRef.current = sessionId）：
  //    新建会话时 sessionId 先于路由生效，若不显式指派，流启动的瞬间 ref 还停在旧值，
  //    会把这次发送自己的 chunk 也丢掉。
  //
  // 用它来判断「这条流还属不属于当前显示的会话」——中途切会话后，旧流的在途 chunk 必须
  // 丢弃，否则会把上一个会话的内容写进当前会话（串台 bug）。
  //
  // 不能用 activeSession state：它是「会话数据已加载完」才置位的，加载期间是 null/旧值；
  // 而串台恰恰发生在切换的瞬间（新会话还在加载、旧流还在吐 chunk）。
  const displayedSessionRef = useRef<string | null>(initialSessionId ?? null);
  // 路由**变化**时同步（render 阶段直接赋值，保证任何时刻读到的都是本次渲染的值）。
  // 只在路由值真的变了的时候覆盖，避免把「发送时显式指派的新会话 id」冲掉
  // ——新建会话时 sessionId 先于路由生效，那一帧路由还是旧值/undefined。
  const lastRouteSessionRef = useRef<string | null>(initialSessionId ?? null);
  const routeSessionId = initialSessionId ?? null;
  if (lastRouteSessionRef.current !== routeSessionId) {
    lastRouteSessionRef.current = routeSessionId;
    displayedSessionRef.current = routeSessionId;
  }

  /**
   * 生成「该会话是否仍是当前显示会话」的判定函数，供 consumeStream 丢弃过期写入。
   *
   * 注意：流的 sessionId 目前**总是非空**（handleSend 先 createSession 拿 id 再启动流，
   * 续跑 / 恢复也都带 id），所以下面的 null 分支只是防御 —— 「新会话还没有 id」那一帧
   * 靠 handleSend 里 `displayedSessionRef.current = sessionId` 的显式指派兜住，
   * 那句是隐性的硬依赖，别删。
   */
  const sessionActiveChecker = useCallback((sessionId: string | null) => () => {
    const cur = displayedSessionRef.current;
    if (sessionId) return cur === sessionId;
    return !cur;
  }, []);

  // 输入框状态机：按 session 缓存 draft 和排队消息
  const inputStore = useInputStore();
  // 输入框附件（贴图等）也由 inputStore 管理：切走会话时随快照保存，切回时恢复
  const { files: pendingFiles, setFiles: setPendingFiles } = inputStore;
  const inputStoreRef = useRef(inputStore);
  inputStoreRef.current = inputStore;

  const preview = usePreview();
  const previewOpen = !!preview.file;
  // useRef 的参数每次渲染都会求值：原先传 getStoredPanelSize() 等于每帧读一次
  // localStorage（ChatView 流式期间每几十毫秒重渲染一次），纯属浪费。
  // ref 是拖动过程中的累加基准，初始值要与面板实际宽度一致，否则第一次拖动会跳变；
  // 这里用已惰性求值过的 state 值同步（只在首帧需要，后续由 handleResizeEnd 维护）。
  const [panelWidth, setPanelWidth] = useState(() => getStoredPanelSize());
  const panelWidthRef = useRef(panelWidth);
  const containerRef = useRef<HTMLDivElement>(null);

  const handleResize = useCallback((deltaX: number) => {
    const container = containerRef.current;
    if (!container) return;
    const totalWidth = container.offsetWidth;
    const newPct = Math.max(20, Math.min(60, panelWidthRef.current + (-deltaX / totalWidth) * 100));
    setPanelWidth(newPct);
  }, []);

  const handleResizeEnd = useCallback(() => {
    setPanelWidth((current) => {
      panelWidthRef.current = current;
      storePanelSize(current);
      return current;
    });
  }, []);

  return { initialSessionId, navigate, pathname, messages, setMessages, messagesRef, streaming, setStreaming, hasOlder, setHasOlder, loadingOlder, setLoadingOlder, olderReqSessionRef, streamingRef, _setStreaming, bgTasks, setBgTasks, bgPolling, setBgPolling, stopping, setStopping, activeSession, setActiveSession, sessionTitle, setSessionTitle, kernelSessionId, setKernelSessionId, kernelKind, setKernelKind, sessionSource, setSessionSource, sessionIsScheduled, setSessionIsScheduled, sessionPinnedAt, setSessionPinnedAt, pinTogglingRef, sessionUsage, setSessionUsage, models, setModels, selectedModel, setSelectedModel, quote, setQuote, schedules, setSchedules, showOnboarding, setShowOnboarding, consentRequest, setConsentRequest, consentExpired, setConsentExpired, cleanupConfirm, setCleanupConfirm, askUserRequest, setAskUserRequest, waitforUserRequest, setWaitForUserRequest, mode, setMode, autoConsent, setAutoConsent, handleAutoConsentChange, loadingSession, setLoadingSession, modes, setModes, annotationsByMessage, setAnnotationsByMessage, readingMessage, setReadingMessage, shareMessage, setShareMessage, shareDefaultKey, setShareDefaultKey, streamAbortRef, refreshChainRef, sessionLoadRef, lastLoadedSessionRef, displayedSessionRef, lastRouteSessionRef, routeSessionId, sessionActiveChecker, inputStore, pendingFiles, setPendingFiles, inputStoreRef, preview, previewOpen, panelWidth, setPanelWidth, panelWidthRef, containerRef, handleResize, handleResizeEnd, serverActiveSessions, authoritativeActivePoll };
}

export type ChatState = ReturnType<typeof useChatState>;
