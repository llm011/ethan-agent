import { invalidateSupplementStream, isStreamInteraction } from "@ethan/shared/chat/supplement-scope";
import type { PendingSupplement } from "@ethan/shared/chat/supplement-images";
import { deleteSupplementImages, fetchSupplementImage, hasCurrentSupplementStream, isCurrentSupplementStream } from "@/lib/api-chat";
import { useState, useRef, useEffect, useCallback } from "react";

import { fetchSession, fetchSessionPage, deleteMessage, getServerUrl, resumeFromMessage, injectMessage, injectSupplementImages, deleteInjectedMessage, cancelToolCall, respondConsent, respondAskUser, respondWaitForUser, getAnnotationsBatch, type Annotation } from "@/lib/api";

import { mergeSessionPageIntoCache } from "@/lib/session-cache";
import { IDLE_SESSION_REFRESH_EVENT } from "@/components/chat/use-live-sessions";
import { useZombieStreamGuard } from "@ethan/shared/chat/use-zombie-stream-guard";

import { MESSAGE_PAGE_SIZE, isPersistedId, prependOlderMessages, replaceTailKeepOlder } from "@ethan/shared/chat/history";
import { SupplementHttpError, supplementAckUnknown, supplementFailureText } from "@ethan/shared/chat/supplement-error";
import { useRejectedSupplements, type SubmitSupplement } from "@ethan/shared/chat/use-rejected-supplements";
import type { Message } from "@ethan/shared/chat/types";

import { useConversationFind } from "@ethan/shared/chat/conversation-find";
import { mergeFindHistory } from "@ethan/shared/chat/find-history";

import { mapDetailMessages } from "@/components/chat/chat-helpers";
import { consumeStream } from "@/components/chat/use-chat-stream";

import type { ChatState } from "./use-chat-state";

export function useChatActions(state: ChatState) {
  const {
    initialSessionId, navigate, pathname, messages, setMessages,
    messagesRef, streaming, setStreaming, hasOlder, setHasOlder,
    loadingOlder, setLoadingOlder, olderReqSessionRef, streamingRef, _setStreaming,
    bgTasks, setBgTasks, bgPolling, setBgPolling, stopping,
    setStopping, activeSession, setActiveSession, sessionTitle, setSessionTitle,
    kernelSessionId, setKernelSessionId, kernelKind, setKernelKind, sessionSource,
    setSessionSource, sessionPinnedAt, setSessionPinnedAt, pinTogglingRef, sessionUsage,
    setSessionUsage, models, setModels, selectedModel, setSelectedModel,
    quote, setQuote, schedules, setSchedules, showOnboarding,
    setShowOnboarding, consentRequest, setConsentRequest, consentExpired, setConsentExpired,
    cleanupConfirm, setCleanupConfirm, askUserRequest, setAskUserRequest, waitforUserRequest,
    setWaitForUserRequest, mode, setMode, autoConsent, setAutoConsent,
    handleAutoConsentChange, loadingSession, setLoadingSession, modes, setModes,
    annotationsByMessage, setAnnotationsByMessage, readingMessage, setReadingMessage, shareMessage,
    setShareMessage, shareDefaultKey, setShareDefaultKey, streamAbortRef, refreshChainRef,
    sessionLoadRef, lastLoadedSessionRef, displayedSessionRef, lastRouteSessionRef, routeSessionId,
    sessionActiveChecker, inputStore, pendingFiles, setPendingFiles, inputStoreRef,
    preview, previewOpen, panelWidth, setPanelWidth, panelWidthRef,
    containerRef, handleResize, handleResizeEnd, authoritativeActivePoll,
  } = state;
  const fetchAnnotationsFor = async (msgs: Message[]) => {
    const ids = msgs.filter((m) => m.role === "assistant" && m.id != null).map((m) => m.id as number);
    if (ids.length === 0) return;
    try {
      const map = await getAnnotationsBatch(ids);
      setAnnotationsByMessage((prev) => ({ ...prev, ...map }));
    } catch {}
  };

  const handleConsentRespond = async (requestId: string, allowed: boolean, message?: string) => {
    if (activeSession && (!isCurrentSupplementStream(activeSession, streamAbortRef.current?.signal) ||
        !isStreamInteraction(streamAbortRef.current?.signal, requestId))) return;
    try {
      const res = await respondConsent(requestId, allowed, message);
      if (res.ok) {
        setConsentRequest(null);
      } else {
        // 迟到的响应：请求已被后端超时清理。直接关卡片会让用户误以为「允许」
        // 生效，而命令实际早已按拒绝处理——标记失效交由用户确认关闭。
        setConsentExpired(true);
      }
    } catch (err) {
      // 回传失败保留卡片让用户重试，否则 agent 会一直等到超时
      console.error("consent 回传失败:", err);
    }
  };

  const handleCleanupRespond = async (requestId: string, action: "close" | "keep") => {
    if (activeSession && (!isCurrentSupplementStream(activeSession, streamAbortRef.current?.signal) ||
        !isStreamInteraction(streamAbortRef.current?.signal, requestId))) return;
    try {
      const { respondBrowserCleanup } = await import("@/lib/api-base");
      await respondBrowserCleanup(requestId, action);
    } catch (err) {
      console.error("cleanup 回传失败:", err);
    }
    setCleanupConfirm(null);
  };

  const handleAskUserRespond = async (requestId: string, value: string) => {
    if (activeSession && (!isCurrentSupplementStream(activeSession, streamAbortRef.current?.signal) ||
        !isStreamInteraction(streamAbortRef.current?.signal, requestId))) return;
    try {
      await respondAskUser(requestId, value);
      setAskUserRequest(null);
    } catch (err) {
      // 回传失败保留卡片让用户重试，否则 agent 会一直等到超时
      console.error("ask_user 回传失败:", err);
    }
  };

  const handleWaitForUserRespond = async (requestId: string, value: string) => {
    if (activeSession && (!isCurrentSupplementStream(activeSession, streamAbortRef.current?.signal) ||
        !isStreamInteraction(streamAbortRef.current?.signal, requestId))) return;
    try {
      await respondWaitForUser(requestId, value);
      setWaitForUserRequest(null);
    } catch (err) {
      // 回传失败保留卡片让用户重试，否则 agent 会一直等到超时
      console.error("wait_for_user 回传失败:", err);
    }
  };

  const handleRead = useCallback((msg: Message) => {
    if (msg.id == null) return;
    setReadingMessage(msg);
  }, []);

  const handleAnnotationsChange = (next: Annotation[]) => {
    if (readingMessage?.id == null) return;
    const mid = readingMessage.id;
    setAnnotationsByMessage((prev) => ({ ...prev, [mid]: next }));
  };

  // 阅读模式编辑正文回写：更新内存 state（desktop 无离线缓存层）
  const handleEditContent = useCallback((mid: number, content: string) => {
    setMessages(prev => prev.map(m => (m.id === mid ? { ...m, content } : m)));
    setReadingMessage(prev => (prev && prev.id === mid ? { ...prev, content } : prev));
  }, []);

  const handleShare = useCallback((msg: Message) => {
    const key = msg.id != null ? `id:${msg.id}` : `idx:${messagesRef.current.indexOf(msg)}`;
    setShareDefaultKey(key);
    setShareMessage(msg);
  }, []);

  const handleDelete = useCallback(async (msg: Message) => {
    // 删除是写操作，必须有落库后的数字 id（流式中的占位消息还不存在于后端）
    if (!activeSession || !isPersistedId(msg.id)) return;
    if (!confirm("确定删除这条消息？删除后从会话移除，后续对话不再带上其上下文。")) return;
    try {
      await deleteMessage(activeSession, msg.id);
      setMessages(prev => prev.filter(m => m.id !== msg.id));
    } catch (e) {
      alert(e instanceof Error ? e.message : "删除失败");
    }
  }, [activeSession]);

  // 运行中「补充信息」待处理列表：SSE injected_added/injected/injected_removed 事件驱动，
  // 刷新后从 session detail 的 pending_injected（DB 持久化镜像）恢复。
  const [pendingInjected, setPendingInjected] = useState<PendingSupplement[]>([]);

  // 运行中「补充信息」：调 POST /chat/{id}/inject，把内容塞入 ChatRun inbox。
  // agent loop 下一轮调模型前会 append 到 working 末尾（prompt 结尾）。
  // 无活跃 run 时后端返回 409，这里返回 {ok:false, error} 由 InjectBox 提示。
  const pendingSupplementRequests = useRef(new Set<string>());
  const supplementSession = activeSession && sessionActiveChecker(activeSession)() ? activeSession : null;
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== null && !["ethan_active_server_id", "ethan_api_url", "ethan_token", "ethan_server_profiles"].includes(event.key)) return;
      const owner = streamAbortRef.current;
      if (!activeSession || !owner || isCurrentSupplementStream(activeSession, owner.signal)) return;
      invalidateSupplementStream(owner.signal);
      owner.abort();
      setPendingInjected([]);
      setConsentRequest(null);
      setCleanupConfirm(null);
      setAskUserRequest(null);
      setWaitForUserRequest(null);
      _setStreaming(false);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [activeSession, streamAbortRef, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, _setStreaming]);
  const supplementServer = getServerUrl();
  const { rejectedSupplements, recoveryMemoryOnly, updateRejectedSupplement } = useRejectedSupplements(supplementServer, supplementSession);
  const handleInject = useCallback<SubmitSupplement>(async (content, draft, submissionId, imageSubmission) => {
    if (imageSubmission && (!supplementSession || !sessionActiveChecker(supplementSession)() ||
        !hasCurrentSupplementStream(supplementSession, streamAbortRef.current?.signal) || !streamingRef.current ||
        messagesRef.current.at(-1)?.supplementImageRunId !== imageSubmission.runId ||
        messagesRef.current.at(-1)?.supplementImageCapability !== imageSubmission.capability)) {
      return { ok: false, error: "任务已改变，图片未提交；请确认后重新选择" };
    }
    if (!supplementSession || !sessionActiveChecker(supplementSession)()) return { ok: false, error: "无活跃会话" };
    if (!isCurrentSupplementStream(supplementSession, streamAbortRef.current?.signal)) return { ok: false, error: "连接已改变，未提交补充信息" };
    const pending = pendingSupplementRequests.current;
    if (pending.has(supplementSession)) return { ok: false, error: "已有补充信息正在提交" };
    pending.add(supplementSession);
    const streamOwner = streamAbortRef.current;
    try {
      if (imageSubmission) {
        const result = await injectSupplementImages(supplementSession, imageSubmission.runId, imageSubmission.capability, submissionId, content, imageSubmission.images, streamOwner?.signal);
        if (result.uncertain) return { ok: false, uncertain: true, error: supplementAckUnknown };
        if (!result.ok) throw new Error("提交失败");
        return { ok: true };
      }
      const res = await injectMessage(supplementSession, content);
      if (!res.ok) throw new Error("提交失败");
      updateRejectedSupplement(submissionId);
      // A late HTTP response must not append to another conversation or a finished run.
      if (res.id && streamingRef.current && streamAbortRef.current === streamOwner && sessionActiveChecker(supplementSession)()) {
        setPendingInjected(prev => (prev.some(p => p.id === res.id) ? prev : [...prev, { id: res.id!, content }]));
      }
      return { ok: true };
    } catch (e) {
      // This state outlives the streamed message. Keep it under the originating conversation.
      const failure = e instanceof SupplementHttpError ? e.failure : "failed";
      if (!imageSubmission) updateRejectedSupplement(submissionId, { id: submissionId, draft, failure });
      return { ok: false, error: supplementFailureText(failure) };
    } finally {
      pending.delete(supplementSession);
    }
  }, [supplementSession, supplementServer, updateRejectedSupplement, sessionActiveChecker, streamAbortRef, streamingRef, messagesRef]);

  // 待处理区点 × 删除一条补充信息（处理前才可删）。
  // 等 DELETE 成功才本地移除：删除失败时后端不会 emit injected_removed，
  // 乐观移除会导致 UI 不显示、run 队列/DB 镜像里仍在，模型下一轮照样读到。
  const fetchPendingImage = useCallback((sessionId: string, runId: string, id: string, index: number, signal: AbortSignal) =>
    fetchSupplementImage(sessionId, runId, id, index, streamAbortRef.current?.signal, signal), [streamAbortRef]);

  const handleRemoveInjected = useCallback(async (injId: string, runId?: string) => {
    if (!activeSession || !isCurrentSupplementStream(activeSession, streamAbortRef.current?.signal)) return;
    try {
      if (runId) await deleteSupplementImages(activeSession, runId, injId, streamAbortRef.current?.signal);
      else await deleteInjectedMessage(activeSession, injId);
      setPendingInjected(prev => prev.filter(p => p.id !== injId));
    } catch (e) {
      alert(e instanceof Error && e.message ? e.message : "删除失败，请稍后重试");
    }
  }, [activeSession]);

  const handleCancelTool = useCallback(async (toolCallId: string) => {
    if (!activeSession) return;
    try {
      await cancelToolCall(activeSession, toolCallId);
    } catch {
      // 静默失败：取消是 best-effort 操作，不弹错误提示
    }
  }, [activeSession]);

  const inputRef = useRef<HTMLTextAreaElement>(null);

  const handleQuote = useCallback((m: Message) => {
    setQuote({ role: m.role, content: m.content, message_id: isPersistedId(m.id) ? m.id : undefined });
    setTimeout(() => inputRef.current?.focus(), 30);
  }, []);

  const handleSendRef = useRef<(text: string) => void>(() => {});
  const handleCardAction = useCallback((text: string) => {
    handleSendRef.current(text);
  }, []);

  // 用户点击「操作完成，继续」按钮后，自动发送预设消息让 Agent 继续执行
  const handleActionConfirm = useCallback((message: string) => {
    handleSendRef.current(message);
  }, []);

  // 后台会话（定时任务等）执行中无 SSE 可连时，供「任务执行中」占位条拉取最新消息。
  // 不清空旧消息/不闪 loading：静默替换；正在流式输出时跳过，避免覆盖实时消息。
  // 上滚加载更早一页。
  // 以「当前列表里最旧的已落库消息 id」当 before 游标往后翻；拿到的一页按 id 去重
  // 前插，并用后端返回的 has_more 决定还能不能继续翻。
  const handleLoadOlder = useCallback(async () => {
    const sid = activeSession;
    if (!sid || loadingOlder || fullHistorySessionRef.current === sid) return;

    // 找最旧的「已落库」消息 id：临时 id / 本地乐观消息不能当游标（后端不认识）。
    const oldest = messagesRef.current.find(
      (m) => typeof m.id === "number" && Number.isFinite(m.id),
    );
    if (typeof oldest?.id !== "number") {
      setHasOlder(false);
      return;
    }

    olderReqSessionRef.current = sid;
    setLoadingOlder(true);
    try {
      const detail = await fetchSessionPage(sid, { limit: MESSAGE_PAGE_SIZE, before: oldest.id });
      // 会话已切走：丢弃这一页，避免串台
      if (olderReqSessionRef.current !== sid || !detail) return;
      const older = mapDetailMessages(detail);
      if (older.length > 0) {
        setMessages((prev) => prependOlderMessages(prev, older));
        fetchAnnotationsFor(older);
      }
      setHasOlder(detail.has_more ?? older.length >= MESSAGE_PAGE_SIZE);
    } catch {
      // 拉取失败：保留 hasOlder 原值，用户再上滚还能重试
    } finally {
      if (olderReqSessionRef.current === sid) {
        olderReqSessionRef.current = null;
        setLoadingOlder(false);
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession, loadingOlder]);

  const handleRefreshSession = useCallback(async (force = false) => {
    const sid = activeSession;
    // force=true 仅供僵尸 streaming 对账使用：那时 streaming 正在复位，
    // 不能被下面的 streaming 守卫挡掉。
    if (!sid || (!force && (streaming || bgPolling))) return;
    // 会话加载 / 流式续接正持有这个会话的消息列表：此时再拉一页并替换，两条路径会
    // 交错覆盖同一份状态（见 sessionLoadRef 的注释）。放弃这次刷新是安全的 ——
    // 加载路径本身会渲染最新一页，而它在途期间的任何变化都会被下一次轮询捕获。
    if (sessionLoadRef.current === sid) return;
    // 同一时刻只允许一次在途刷新：串行化用「上一次的 promise」而不是一个 boolean ——
    // 订阅者（占位条的 5s 轮询 / 后台变化的 3s 轮询）随时可能在上一发还没回来时再触发，
    // 用 boolean 的话第二发会被直接丢掉，而第二发往往才是真正需要的那次（新内容到了）。
    const owner = streamAbortRef.current;
    const stillCurrent = () => displayedSessionRef.current === sid
      && streamAbortRef.current === owner && !streamingRef.current;
    const prev = refreshChainRef.current;
    let release!: () => void;
    refreshChainRef.current = new Promise<void>((r) => (release = r));
    try {
      if (prev) await prev;
      if (!stillCurrent()) return;
      // 只拉最近一页：这里是「后台会话执行中」的静默刷新，全量拉长会话要好几秒。
      // 用 replaceTailKeepOlder 保留用户已上滚翻出来的更早历史，不能整表替换。
      const detail = await fetchSessionPage(sid, { limit: MESSAGE_PAGE_SIZE }).catch(() => null);
      if (!detail || !stillCurrent()) return;
      // 只合并进已有全量缓存，不覆盖（这一页只有最近 30 条）
      mergeSessionPageIntoCache(sid, detail);
      setSessionTitle(detail.title || "");
      const loaded = mapDetailMessages(detail);
      setMessages((prev) => stillCurrent() ? replaceTailKeepOlder(prev, loaded) : prev);
      fetchAnnotationsFor(loaded);
      const historicUsage = detail.messages
        .filter((m: any) => m.role === "assistant" && m.usage)
        .reduce((acc: any, m: any) => ({
          input: acc.input + (m.usage.input || 0),
          output: acc.output + (m.usage.output || 0),
          cache: acc.cache + (m.usage.cache || 0),
        }), { input: 0, output: 0, cache: 0 });
      setSessionUsage(historicUsage);
    } finally {
      release();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession, streaming, bgPolling]);

  // 后台（定时任务、别的窗口、CLI、渠道）往当前会话追加内容后，把界面拉上来。
  //
  // 信号来自 useLiveSessions（消费 /poll 的 updated_at 与 active_sessions 变化），
  // 这里只负责判断「变的是不是我正开着的这条」——事件里带的是会话 id 列表，
  // 不是内容，所以刷新仍然走 handleRefreshSession 那条「拉一页尾部、保留更早历史」的路径。
  //
  // 三个刻意的小决定：
  //
  // 1. sessionIds 为空数组表示「列表本身的形状变了（有会话新增/消失），但没有任何一条
  //    的时间戳前进」。新增一条会话不会改动当前这条的尾部，所以这种情况不刷新 ——
  //    否则每开一个新会话，所有打开的窗口都要白拉一次。
  // 3. 用 displayedSessionRef 取当前会话，而不是闭包里的 activeSession state：这个监听器
  //    只为 handleRefreshSession 重挂，而 handleRefreshSession 挂着
  //    eslint-disable exhaustive-deps，它的闭包同样可能停在旧会话上。
  //    之所以能用 displayedSessionRef：切会话时它和 activeSession 是同一批赋值一起写的
  //    （见上面 displaySession 那段的说明），语义上它就是「此刻正在显示的会话」，
  //    而且比 state 更早、更可靠 —— state 要等会话数据加载完才置位，加载期间是 null。
  //    刻意**不**为 activeSession 再补一个镜像 ref：那会变成「同一份状态两处赋值」，
  //    正是这次一起修掉的 streamingRef 脱节 bug 的形态。
  useEffect(() => {
    const handler = (e: Event) => {
      const ids = (e as CustomEvent).detail?.sessionIds as string[] | undefined;
      const sid = displayedSessionRef.current;
      if (!sid || !ids || ids.length === 0) return;
      if (!ids.includes(sid)) return;
      void handleRefreshSession();
    };
    window.addEventListener(IDLE_SESSION_REFRESH_EVENT, handler);
    return () => window.removeEventListener(IDLE_SESSION_REFRESH_EVENT, handler);
  }, [handleRefreshSession]);

  // 僵尸 streaming 兜底：服务端权威集合确认当前会话已无 run、本地 streaming
  // 残留超过宽限期时，abort 挂起的读流，强制拉取定稿页并复位。不调 /stop。
  const reconcileZombieStream = useCallback(() => {
    if (!activeSession) return;
    streamAbortRef.current?.abort();
    setStopping(false);
    _setStreaming(false);
    void handleRefreshSession(true);
  }, [activeSession, streamAbortRef, setStopping, _setStreaming, handleRefreshSession]);

  useZombieStreamGuard({
    streaming,
    sessionId: activeSession,
    authoritativeActivePoll,
    streamOwner: streamAbortRef,
    onReconcile: reconcileZombieStream,
  });

  const handleResume = useCallback(async (msg: Message) => {
    // 续跑要指定「从哪条消息之后继续」，必须是后端认得的真实 id
    if (!activeSession || !isPersistedId(msg.id)) return;
    _setStreaming(true);
    streamAbortRef.current?.abort();
    const ac = new AbortController();
    streamAbortRef.current = ac;
    try {
      const stream = resumeFromMessage(activeSession, msg.id, selectedModel, ac.signal, !!autoConsent);
      await consumeStream(stream, messages, {
        setMessages, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, setBgPolling,
        setSessionTitle, setKernelSessionId, setKernelKind, setSessionUsage, setStopping, setStreaming: _setStreaming, setPendingInjected,
        activeSession,
        isSessionActive: sessionActiveChecker(activeSession),
        isStreamOwner: () => streamAbortRef.current === ac,
      }, false, ac.signal);
    } catch (e) {
      if (ac.signal.aborted || streamAbortRef.current !== ac || !sessionActiveChecker(activeSession)()) return;
      _setStreaming(false);
      // 恢复有 4 条失败路径（目标不存在 / 需人工确认 / 会话已有运行中任务 / 排队失败），
      // 后端返回的 detail 里就是原因。原先这里空 catch 把它整个吞掉，用户只看到
      // 「点了没反应」——409「在途工具可能已有副作用」这类必须让人看见的决定被吞了。
      // 用户自己 abort（换会话 / 点停止）不是错误，不弹提示。
      const reason = e instanceof Error ? e.message : "未知错误";
      setMessages(prev => [...prev, {
        role: "assistant",
        content: `⚠️ 继续执行失败：${reason}`,
        created_at: Date.now() / 1000,
      }]);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession, messages, selectedModel, autoConsent]);

  const justFinishedRef = useRef<string | null>(null);

  const chatRootRef = useRef<HTMLDivElement>(null);
  const historyReadyRef = useRef(false);
  const fullHistorySessionRef = useRef<string | null>(null);
  const historyGenerationRef = useRef(0);
  const find = useConversationFind({
    sessionKey: initialSessionId ?? null,
    messages: activeSession === (initialSessionId ?? null) ? messages : [],
    enabled: /^\/chat(?:\/|$)/.test(pathname ?? "") && !readingMessage && !shareMessage,
    rootRef: chatRootRef,
    loadHistory: async (signal) => {
      const sid = initialSessionId ?? activeSession;
      if (!sid) return;
      // A full snapshot is only merged after the initial page owns/releases the list.
      const generation = historyGenerationRef.current;
      while (!historyReadyRef.current) {
        await new Promise(resolve => setTimeout(resolve, 50));
        if (signal.aborted || generation !== historyGenerationRef.current || displayedSessionRef.current !== sid) return;
      }
      const detail = await fetchSession(sid);
      if (signal.aborted || generation !== historyGenerationRef.current || displayedSessionRef.current !== sid) return;
      const full = mapDetailMessages(detail);
      setMessages(prev => signal.aborted || generation !== historyGenerationRef.current || displayedSessionRef.current !== sid
        ? prev : mergeFindHistory(prev, full));
      fullHistorySessionRef.current = sid;
      olderReqSessionRef.current = null;
      setLoadingOlder(false);
      setHasOlder(false);
      fetchAnnotationsFor(full);
    },
  });

  return { fetchPendingImage, fetchAnnotationsFor, handleConsentRespond, handleCleanupRespond, handleAskUserRespond, handleWaitForUserRespond, handleRead, handleAnnotationsChange, handleEditContent, handleShare, handleDelete, pendingInjected, setPendingInjected, handleInject, rejectedSupplements, recoveryMemoryOnly, updateRejectedSupplement, handleRemoveInjected, handleCancelTool, inputRef, handleQuote, handleSendRef, handleCardAction, handleActionConfirm, handleLoadOlder, handleRefreshSession, handleResume, justFinishedRef, chatRootRef, historyReadyRef, fullHistorySessionRef, historyGenerationRef, find };
}

export type ChatActions = ReturnType<typeof useChatActions>;
