"use client";

import { useRef, useEffect, useCallback } from "react";

import { ChatMessage, fetchModels, fetchModes, fetchSession, fetchSessionPage, fetchSchedules, streamChat, streamResume, fetchOnboardingStatus, fetchAgentSettings } from "@/lib/api";
import { isScheduledSession } from "@/lib/api-sessions";
import { mergeSessionPageIntoCache, readSessionDetail } from "@/lib/session-db";
import { MESSAGE_PAGE_SIZE, replaceTailKeepOlder } from "@ethan/shared/chat/history";
import { normalizeModelRef, fullModelId } from "@ethan/shared/lib/model-ref";

import { mapDetailMessages, historicUsageOf, pendingFileToImagePayload, toChatFiles } from "@/components/chat/chat-helpers";
import { consumeStream } from "@/components/chat/use-chat-stream";

import type { ChatState } from "./use-chat-state";
import type { ChatActions } from "./use-chat-actions";

export function useChatLifecycle(state: ChatState, actions: ChatActions) {
  const {
    initialSessionId, router, pathname, messages, setMessages,
    messagesRef, streaming, setStreaming, hasOlder, setHasOlder,
    loadingOlder, setLoadingOlder, olderReqSessionRef, streamingRef, _setStreaming,
    streamAbortRef, refreshChainRef, sessionLoadRef, lastLoadedSessionRef, displayedSessionRef,
    activeSessionRef, setActiveSessionBoth, lastRouteSessionRef, routeSessionId, sessionActiveChecker,
    bgPolling, setBgPolling, bgTasks, setBgTasks, stopping,
    setStopping, activeSession, setActiveSession, sessionTitle, setSessionTitle,
    kernelSessionId, setKernelSessionId, kernelKind, setKernelKind, sessionSource,
    setSessionSource, sessionIsScheduled, setSessionIsScheduled, sessionPinnedAt, setSessionPinnedAt, pinTogglingRef, sessionUsage,
    setSessionUsage, models, setModels, selectedModel, setSelectedModel,
    quote, setQuote, schedules, setSchedules, showOnboarding,
    setShowOnboarding, consentRequest, setConsentRequest, consentExpired, setConsentExpired,
    cleanupConfirm, setCleanupConfirm, askUserRequest, setAskUserRequest, waitforUserRequest,
    setWaitForUserRequest, mode, setMode, autoConsent, setAutoConsent,
    handleAutoConsentChange, loadingSession, setLoadingSession, modes, setModes,
    annotationsByMessage, setAnnotationsByMessage, readingMessage, setReadingMessage, shareMessage,
    setShareMessage, shareDefaultKey, setShareDefaultKey, inputStore, pendingFiles,
    setPendingFiles, inputStoreRef, preview, previewOpen, panelWidthRef,
    panelWidth, setPanelWidth, containerRef, handleResize, handleResizeEnd, serverActiveSessions,
  } = state;
  const {
    fetchAnnotationsFor, handleConsentRespond, handleCleanupRespond, handleAskUserRespond, handleWaitForUserRespond,
    handleRead, handleAnnotationsChange, handleEditContent, handleShare, handleDelete,
    pendingInjected, setPendingInjected, handleInject, handleRemoveInjected, handleQuote,
    handleSendRef, handleCardAction, handleCancelTool, handleActionConfirm, handleLoadOlder,
    handleRefreshSession, handleResume, inputRef, justFinishedRef, chatRootRef,
    historyReadyRef, fullHistorySessionRef, historyGenerationRef, find,
  } = actions;
  // models 的最新值 ref：会话加载 effect 只依赖 initialSessionId，闭包里的 models
  // 可能是旧值/空数组；异步 settings 返回后归一化默认模型时要读最新列表。
  const modelsRef = useRef(models);
  useEffect(() => { modelsRef.current = models; }, [models]);
  // Load session when route param changes
  useEffect(() => {
    // 守卫：handleSend 刚创建了新会话并启动了流式响应，replaceState 触发了
    // initialSessionId 变化。此时绝不能 abort 正在进行的流。
    // 标记只允许消费一次，无论是否命中都无条件清掉（对齐 desktop）：
    // 否则「加载 A 时发消息 → 切 B → 切回 A」时残留标记会让 effect 跳过加载，
    // activeSession 停留在 B，后续发送会静默发到 B。
    const skipLoad = justFinishedRef.current === initialSessionId;
    justFinishedRef.current = null;
    if (skipLoad) { historyReadyRef.current = true; return; }

    historyReadyRef.current = false;
    historyGenerationRef.current += 1;
    fullHistorySessionRef.current = null;
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;

    // 切会话时先把分页状态归零：否则上一个会话的 hasOlder 会残留，
    // 新会话（可能只有 3 条）会误以为还能往上翻。
    // 在途的翻页请求靠 olderReqSessionRef 失配丢弃，不会串到新会话。
    olderReqSessionRef.current = null;
    setHasOlder(false);
    setLoadingOlder(false);
    // 先交还上一次加载的独占权（若还归自己）：走到这里说明这次 effect 已经接管了
    // 消息列表，标记马上会按本次会话重写。清掉是为了让下面那些提前 return 的分支
    // 不会把「上一个会话」的标记留在原地 —— handleRefreshSession 是按会话 id 比的，
    // 留着一条过期的 id 不会误挡谁，但读代码的人得靠推理才能确认这一点。
    if (sessionLoadRef.current === lastLoadedSessionRef.current) sessionLoadRef.current = null;
    lastLoadedSessionRef.current = initialSessionId ?? null;

    if (!initialSessionId) {
      // 切换到新会话 — 保存当前输入并切换状态机
      inputStore.switchTo(null, inputRef.current?.value);
      setActiveSessionBoth(null);
      setSessionTitle("");
      setMessages([]);
      setSessionUsage({ input: 0, output: 0, cache: 0 });
      setPendingInjected([]);
      setSessionSource("web");
      setSessionIsScheduled(false);
      setSessionPinnedAt(0);
      // 切到新会话：清掉上一轮的外部内核 id，否则会显示别的对话的 session
      setKernelSessionId("");
      setKernelKind("");
      setMode("");
      setLoadingSession(false);
      // 重置 transient 状态：否则旧会话残留的 streaming=true 会让 handleSend
      // 的 `if (streaming) return;` 直接拦截，导致新会话无法创建（刷新才恢复）
      _setStreaming(false);
      setStopping(false);
      setBgPolling(null);
      setConsentRequest(null);
      setCleanupConfirm(null);
      setAskUserRequest(null);
      setWaitForUserRequest(null);
      fetchAgentSettings().then((settings) => {
        // 新建会话显式回到默认模型（不归因于「保留上次选择」）。归一化裸 id：
        // 唯一命中补 provider 前缀，重名则保留歧义交给选择器提示。
        if (settings.default_model) {
          setSelectedModel((prev) => normalizeModelRef(settings.default_model, modelsRef.current));
        }
      }).catch(() => {});
      return;
    }

    if (initialSessionId === activeSession && streaming) return;

    // 切换到目标会话 — 保存当前输入并恢复目标会话的输入状态
    inputStore.switchTo(initialSessionId, inputRef.current?.value);

    // 本次加载期间独占这个消息列表：静默刷新看到这个标记会主动让路（见 handleRefreshSession）。
    // 放在这里而不是 effect 开头：上面的「新会话 / 已在该会话且流式中」两个分支会提前
    // return，它们根本没有要写入的列表，不该抢独占权。
    sessionLoadRef.current = initialSessionId;

    // 重置 transient 状态：防止旧会话的 streaming 残留阻塞新会话操作
    _setStreaming(false);
    setStopping(false);
    setBgPolling(null);
    setConsentRequest(null);
    setCleanupConfirm(null);
    setAskUserRequest(null);
    setWaitForUserRequest(null);

    // SWR：先读 IndexedDB 缓存立即渲染，网络请求在后台刷新。
    // 命中缓存时不要置 loading——否则侧边栏转圈、消息区白屏，体感反而是「卡」。
    let cancelled = false;
    const ownerAtLoad = streamAbortRef.current;
    let resumeOwner: AbortController | undefined;
    const isSessionActive = sessionActiveChecker(initialSessionId);
    const isCurrentRoute = () => !cancelled && isSessionActive();
    const isCurrentLoad = () => isCurrentRoute()
      && streamAbortRef.current === (resumeOwner ?? ownerAtLoad) && !resumeOwner?.signal.aborted;
    let cachedHit = false;

    readSessionDetail(initialSessionId).then((cached) => {
      if (!isCurrentLoad() || !cached || cachedHit) return;
      cachedHit = true;
      // 若 handleSend 已基于该会话启动流式响应，别用缓存覆盖实时消息
      if (justFinishedRef.current === initialSessionId) return;
      if (streamingRef.current) return;
      const cachedMsgs = mapDetailMessages(cached);
      setLoadingSession(false);
      setActiveSessionBoth(initialSessionId);
      setSessionTitle(cached.title || "");
      setSessionSource(cached.source || "web");
      setSessionIsScheduled(isScheduledSession(cached));
      setSessionPinnedAt(cached.pinned_at || 0);
      // 恢复外部内核会话 id（刷新页面后仍要能看到）
      setKernelSessionId(cached.kernel_session_id || "");
      setKernelKind(cached.kernel_kind || "");
      setPendingInjected(cached.pending_injected || []);
      setMessages(cachedMsgs);
      setSelectedModel(cached.model);
      setMode(cached.mode || "");
      setSessionUsage(historicUsageOf(cached));
      window.dispatchEvent(new CustomEvent("session:loaded", { detail: { sessionId: initialSessionId } }));
      fetchAnnotationsFor(cachedMsgs);
    }).catch(() => {});

    fetchSessionPage(initialSessionId, { limit: MESSAGE_PAGE_SIZE })
      .then(async (detail) => {
        if (!isCurrentRoute()) return;
        // 竞态保护：如果 handleSend 已经基于 initialSessionId 启动了流式响应，
        // 就不要再用 DB 里的旧消息覆盖正在写入的实时消息；也不要重设 activeSession/title 等。
        if (justFinishedRef.current === initialSessionId) {
          justFinishedRef.current = null;
          // The live send owns the list now; release find's initial-page wait.
          historyReadyRef.current = true;
          return;
        }
        if (!isCurrentLoad()) {
          // A send or manual resume may have taken ownership while cached history was visible.
          historyReadyRef.current = true;
          return;
        }
        setLoadingSession(false);
        window.dispatchEvent(new CustomEvent("session:loaded", { detail: { sessionId: initialSessionId } }));
        setActiveSessionBoth(initialSessionId);
        setSessionTitle(detail.title || "");
        setSessionSource(detail.source || "web");
        setSessionIsScheduled(isScheduledSession(detail));
        setSessionPinnedAt(detail.pinned_at || 0);
        // 刷新后恢复未消费的「补充信息」（DB 持久化镜像）；SSE 回放事件按 id 去重不会重复
        setPendingInjected(detail.pending_injected || []);
        const loaded = mapDetailMessages(detail);
        setMessages(loaded);
        historyReadyRef.current = true;
        fetchAnnotationsFor(loaded);
        setSelectedModel(detail.model);
        setMode(detail.mode || "");
        setSessionUsage(historicUsageOf(detail));
        // 首屏只拉了一页：记下后端说的「还有更早的」，上滚时据此决定要不要再请求。
        // has_more 缺失时（老后端 / 缓存）按「拉满一页就还有」保守推断。
        setHasOlder(detail.has_more ?? loaded.length >= MESSAGE_PAGE_SIZE);
        // 回写离线缓存：只**合并**进已有全量缓存，不覆盖。
        // 这一页只有最近 30 条，直接 writeSessionDetail 会把整会话缓存降级成残页，
        // 离线打开长会话就只能看到 30 条、更早历史永久不可达。
        // 缓存尚未建立时（没有全量缓存过）保持没有——宁可离线无缓存，也不要残缺缓存。
        mergeSessionPageIntoCache(initialSessionId, detail).catch(() => {});

        if (detail.active_run) {
          _setStreaming(true);
          const ac = new AbortController();
          resumeOwner = ac;
          streamAbortRef.current = ac;
          const stream = await streamResume(initialSessionId, ac.signal);
          if (!isCurrentLoad()) { ac.abort(); return; }
          if (stream) {
            const base = loaded.length > 0 && loaded[loaded.length - 1].role === "assistant"
              ? loaded.slice(0, -1)
              : loaded;
            await consumeStream(stream, base, {
              setMessages, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, setBgPolling,
              setSessionTitle, setKernelSessionId, setKernelKind, setSessionUsage, setStopping, setStreaming: _setStreaming, setPendingInjected,
              activeSession: initialSessionId,
              isSessionActive,
              isStreamOwner: () => !cancelled && streamAbortRef.current === ac,
            }, false, ac.signal);
          } else {
            _setStreaming(false);
            // 只取一页：不带 limit 会拉回整个会话历史（含每条 tool_steps 的大字段），
            // 长会话下这是「点进去要等很久」的主要来源之一。
            const fresh = await fetchSessionPage(initialSessionId, { limit: MESSAGE_PAGE_SIZE }).catch(() => null);
            if (!isCurrentLoad()) return;
            if (fresh) {
              const freshMsgs = mapDetailMessages(fresh);
              // 只替换尾部、保住已翻出来的更早历史：这里拿到的只是一页，
              // 整表替换会把用户上滚加载过的消息全部丢掉（且 hasOlder 变 false 后
              // 再也滚不回来）。与其它刷新路径保持一致。
              setMessages(prev => isCurrentLoad() ? replaceTailKeepOlder(prev, freshMsgs) : prev);
              // 这一页的 has_more 说的是「它的最旧一条之上还有没有」，与本地已加载
              // 到哪无关：用户可能已上滚翻过好几页（replaceTailKeepOlder 刚把它们保住），
              // 此时用 has_more=false 覆盖会把 hasOlder 压成 false，用户滚到已加载的
              // 最旧一条后就再也触发不了继续上滚。所以这条刷新路径只在成功回填到
              // 「后端确实还有更早」时才把它置 true，绝不用它把 true 压成 false。
              if (fresh.has_more && fullHistorySessionRef.current !== initialSessionId) setHasOlder(true);
              fetchAnnotationsFor(freshMsgs);
            }
          }
        }
      })
      .catch((err) => {
        if (!isCurrentRoute()) return;
        historyReadyRef.current = true;
        if (!isCurrentLoad()) return;
        // streamResume 只有 204 才返回 null；网络/HTTP 错误必须显式提示并退出 streaming，
        // 不能被误当成「run 已结束」后继续拉一份过期的最终结果。
        const message = err instanceof Error ? err.message : "连接中断";
        setLoadingSession(false);
        window.dispatchEvent(new CustomEvent("session:loaded", { detail: { sessionId: initialSessionId } }));
        setMessages(prev => [...prev, {
          role: "assistant",
          content: `⚠️ 恢复生成失败：${message}`,
          created_at: Date.now() / 1000,
        }]);
        _setStreaming(false);
        setStopping(false);
      })
      .finally(() => {
        // Release initial-load ownership after loading/streaming settles so recovery polling
        // can refresh persisted results. A newer route load must retain its own guard.
        if (!cancelled && sessionLoadRef.current === initialSessionId) {
          sessionLoadRef.current = null;
          lastLoadedSessionRef.current = null;
        }
      });

    return () => {
      cancelled = true;
      // 交还独占权：只在标记仍是自己那次加载时清，避免把接着启动的那次加载的标记抹掉。
      if (sessionLoadRef.current === initialSessionId) {
        sessionLoadRef.current = null;
        lastLoadedSessionRef.current = null;
      }
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSessionId]);

  useEffect(() => {
    Promise.all([fetchModels(), fetchAgentSettings()]).then(([m, settings]) => {
      setModels(m);
      // 优先级：已有选择（切会话恢复）＞ 配置的默认模型 ＞ 列表第一个。
      // 任何来源的裸 id 都归一化：唯一命中补 provider，重名保留歧义交给选择器。
      setSelectedModel((prev) => {
        if (prev) return normalizeModelRef(prev, m);
        if (settings.default_model) return normalizeModelRef(settings.default_model, m);
        return m.length > 0 ? fullModelId(m[0]) : "";
      });
    }).catch(() => {
      // settings 失败：只在模型列表到手后兜底第一个；不要再用裸 id 静默落库，
      // 否则重名模型会直接进入 __need_model_choice__ 哨兵态。
      fetchModels().then((m) => {
        setModels(m);
        if (m.length > 0) {
          setSelectedModel((prev) => (prev ? normalizeModelRef(prev, m) : fullModelId(m[0])));
        }
      }).catch(() => {});
    });
  }, []);

  // 从其他页面（如 Agenda「拆解该安排」）带过来的待发送 prompt：
  // sessionStorage 优先，URL ?q= 兜底。仅新会话视图消费；延迟到 timer 里真正发送时才清除，
  // 这样 StrictMode 双挂载（或挂载后立即切走）时 cleanup 可整体撤销，不会丢 prompt。
  useEffect(() => {
    if (initialSessionId) return;
    let prompt = "";
    try {
      prompt = sessionStorage.getItem("ethan:pending-prompt") || "";
    } catch {}
    let fromUrl = false;
    if (!prompt) {
      const q = new URLSearchParams(window.location.search).get("q");
      if (q) {
        prompt = q;
        fromUrl = true;
      }
    }
    if (!prompt) return;
    const timer = setTimeout(() => {
      try { sessionStorage.removeItem("ethan:pending-prompt"); } catch {}
      // 清掉 URL 里的 ?q=。用 router 导航而不是 window.history.replaceState：
      // 后者只改地址栏、不更新 router，router 的 search 会停在 ?q=...，与真实 URL 失步。
      // replace:true 不产生额外历史项，行为与原 replaceState 等价。
      if (fromUrl) router.replace(window.location.pathname, { scroll: false });
      handleSendRef.current(prompt);
    }, 50);
    return () => clearTimeout(timer);
  }, [initialSessionId]);

  useEffect(() => {
    fetchModes().then(setModes).catch(() => {});
  }, []);

  useEffect(() => {
    if (isScheduledSession({ title: sessionTitle, source: sessionSource, is_scheduled: sessionIsScheduled })) {
      fetchSchedules().then(setSchedules).catch(() => {});
    }
  }, [sessionTitle, sessionSource, sessionIsScheduled]);

  const prevSessionRef = useRef(initialSessionId);
  const queueDrainTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  // 按 sessionId 维护各会话后台 drain 的 AbortController，避免多会话切换时互相误杀
  const bgDrainAbortsRef = useRef<Map<string, AbortController>>(new Map());

  // 后台 drain：轮询旧会话直到 active_run=false，然后逐条发送排队消息
  const startBgDrain = useCallback((sessionId: string) => {
    // 同一会话重复启动时先终止旧任务；不同会话的任务互不影响
    bgDrainAbortsRef.current.get(sessionId)?.abort();
    const ac = new AbortController();
    bgDrainAbortsRef.current.set(sessionId, ac);

    (async () => {
      const POLL_INTERVAL = 2000;
      const MAX_POLLS = 300;

      for (let i = 0; i < MAX_POLLS; i++) {
        if (ac.signal.aborted) return;
        await new Promise((r) => setTimeout(r, POLL_INTERVAL));
        if (ac.signal.aborted) return;

        // 如果用户切回了这个会话，停止后台 drain，交给前台 effect 处理
        if (prevSessionRef.current === sessionId) {
          return;
        }

        try {
          const detail = await fetchSession(sessionId);
          if (detail.active_run) continue;
        } catch {
          return;
        }

        // active_run=false，开始发送排队消息
        const store = inputStoreRef.current;
        const q = store.getQueueForSession(sessionId);
        if (q.length === 0) return;

        const first = q[0];
        // 不提前出队：等流式拿到第一个 chunk（后端已接受请求）才移除，
        // 避免请求失败 / 被中止时排队消息被静默丢弃

        const chatMessages: ChatMessage[] = [{ role: "user", content: first.text }];
        // 排队消息也可能带附件：把元数据带上，后端落库时自动从 _pending 归位
        const firstFiles = toChatFiles([...(first.files || []), ...(first.images || [])]);
        if (firstFiles.length > 0) chatMessages[0].files = firstFiles;
        if (first.images && first.images.length > 0) {
          chatMessages[0].images = await Promise.all(
            first.images.filter((f) => f.isImage).map(pendingFileToImagePayload)
          );
        }

        let accepted = false;
        try {
          const stream = streamChat(chatMessages, undefined, sessionId, { signal: ac.signal });
          // eslint-disable-next-line @typescript-eslint/no-unused-vars
          for await (const _ of stream) {
            // 拿到第一个 chunk 才出队（后端已接受请求）；首个 chunk 前失败/中止的消息留在队列
            if (!accepted) {
              accepted = true;
              store.removeFromQueueForSession(sessionId, first.id);
            }
            if (ac.signal.aborted) return;
          }
        } catch {
          // 请求失败或被中止：尚未出队的消息留在队列里，等下次 drain 或用户手动重发
          return;
        }
        if (!accepted) return;

        // 发送完一条后，检查是否还有更多排队消息 — 继续循环等下一轮 active_run=false
      }
    })().finally(() => {
      // 任务结束（完成/中止/出错）后清理自己的注册，防止 Map 泄漏
      if (bgDrainAbortsRef.current.get(sessionId) === ac) {
        bgDrainAbortsRef.current.delete(sessionId);
      }
    });
  }, []);

  // 组件卸载（离开 chat 页面）时终止所有后台 drain，
  // 防止脱离生命周期的孤儿任务在重新进入后与前台重复消费同一个流
  useEffect(() => {
    const aborts = bgDrainAbortsRef.current;
    return () => {
      aborts.forEach((ac) => ac.abort());
      aborts.clear();
    };
  }, []);

  const prevServerRunningRef = useRef<{ sid: string | null; running: boolean }>({ sid: null, running: false });
  const bgAttachAbortRef = useRef<AbortController | null>(null);
  useEffect(() => {
    return () => {
      bgAttachAbortRef.current?.abort();
      bgAttachAbortRef.current = null;
    };
  }, [activeSession]);

  useEffect(() => {
    const sid = activeSession;
    if (prevServerRunningRef.current.sid !== sid) {
      prevServerRunningRef.current = { sid, running: false };
    }
    const isServerRunning = !!sid && !!serverActiveSessions?.has(sid);
    if (!sid || streamingRef.current || loadingSession) {
      return;
    }
    const becameRunning = isServerRunning && !prevServerRunningRef.current.running;
    prevServerRunningRef.current = { sid, running: isServerRunning };
    if (!becameRunning) {
      return;
    }
    const ac = new AbortController();
    bgAttachAbortRef.current = ac;
    const isSessionActive = sessionActiveChecker(sid);
    const isCurrent = () => !ac.signal.aborted && isSessionActive() && streamAbortRef.current === ac;
    streamAbortRef.current = ac;
    _setStreaming(true);

    (async () => {
      try {
        const detail = await fetchSessionPage(sid, { limit: MESSAGE_PAGE_SIZE });
        if (!isCurrent()) return;
        await mergeSessionPageIntoCache(sid, detail).catch(() => {});
        const loaded = mapDetailMessages(detail);
        setMessages((prev) => isCurrent() ? replaceTailKeepOlder(prev, loaded) : prev);
        if (!detail.active_run) {
          _setStreaming(false);
          return;
        }
        const stream = await streamResume(sid, ac.signal);
        if (!isCurrent()) { ac.abort(); return; }
        if (stream) {
          const base = loaded.length > 0 && loaded[loaded.length - 1].role === "assistant"
            ? loaded.slice(0, -1)
            : loaded;
          await consumeStream(stream, base, {
            setMessages, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, setBgPolling,
            setSessionTitle, setKernelSessionId, setKernelKind, setSessionUsage, setStopping, setStreaming: _setStreaming, setPendingInjected,
            activeSession: sid,
            isSessionActive,
            isStreamOwner: () => !ac.signal.aborted && streamAbortRef.current === ac,
          }, false, ac.signal);
        } else {
          _setStreaming(false);
          void handleRefreshSession(true);
        }
      } catch {
        if (isCurrent()) _setStreaming(false);
      } finally {
        if (bgAttachAbortRef.current === ac) bgAttachAbortRef.current = null;
      }
    })();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession, serverActiveSessions, loadingSession]);

  useEffect(() => {
    if (streaming || find.open) return;
    const timer = setTimeout(() => {
      // A reconnect can mount the supplement while the initial idle timer is pending.
      // Never move focus away from an input or control the user has already selected.
      if (document.activeElement === document.body) inputRef.current?.focus();
    }, 50);
    return () => clearTimeout(timer);
  }, [initialSessionId, streaming, find.open, inputRef]);

  const serverRunning = !!activeSession && !!serverActiveSessions?.has(activeSession);
  useEffect(() => {
    // streaming 结束或服务端运行态归零时 drain 队列；切会话（initialSessionId 变化）不触发
    const sessionChanged = prevSessionRef.current !== initialSessionId;
    const oldSession = prevSessionRef.current;
    prevSessionRef.current = initialSessionId;
    if (sessionChanged) {
      // 切换会话时取消尚未执行的排队消息发送（前台 timer），防止它发到新会话
      if (queueDrainTimerRef.current !== undefined) {
        clearTimeout(queueDrainTimerRef.current);
        queueDrainTimerRef.current = undefined;
      }
      // 如果旧会话有排队消息，启动后台 drain
      if (oldSession) {
        const store = inputStoreRef.current;
        const q = store.getQueueForSession(oldSession);
        if (q.length > 0) {
          startBgDrain(oldSession);
        }
      }
      // 切回的目标会话如果还有后台 drain 在跑（可能正在 stream），立即终止并交还前台：
      // 会话加载检测到 active_run 后会 resume 流式展示，结束后由前台继续 drain 剩余队列
      if (initialSessionId) {
        bgDrainAbortsRef.current.get(initialSessionId)?.abort();
        bgDrainAbortsRef.current.delete(initialSessionId);
      }
      return;
    }

    if (
      !streaming
      && !serverRunning
      && !loadingSession
      && !stopping
      && sessionLoadRef.current !== initialSessionId
      && queueDrainTimerRef.current === undefined
    ) {
      // 运行结束后，如果有排队消息，自动发送第一条（附带其图片）
      const store = inputStoreRef.current;
      if (store.queue.length > 0) {
        const first = store.queue[0];
        store.removeFromQueue(first.id);
        // 恢复该排队消息携带的图片
        if (first.images && first.images.length > 0) {
          setPendingFiles(first.images);
        }
        const targetSession = initialSessionId;
        queueDrainTimerRef.current = setTimeout(() => {
          queueDrainTimerRef.current = undefined;
          // 发送前校验会话未切走，防止竞态导致消息发到错误会话
          if (prevSessionRef.current !== targetSession) return;
          handleSendRef.current(first.text);
        }, 100);
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSessionId, streaming, serverRunning, loadingSession, stopping]);

  useEffect(() => {
    fetchOnboardingStatus().then((status) => {
      if (status.first_time) setShowOnboarding(true);
    }).catch(() => {});
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

}
