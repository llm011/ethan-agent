"use client";

import { useRef, useCallback } from "react";

import { ChatMessage, createSession, streamChat, updateSessionModel } from "@/lib/api";

import type { Message } from "@ethan/shared/chat/types";

import { placeholderTitle, pendingFileToImagePayload } from "@/components/chat/chat-helpers";
import { consumeStream } from "@/components/chat/use-chat-stream";
import { handleCommand } from "@/components/chat/chat-commands";

import type { ChatState } from "./use-chat-state";
import type { ChatActions } from "./use-chat-actions";

export function useChatSend(state: ChatState, actions: ChatActions) {
  const {
    initialSessionId, router, pathname, messages, setMessages,
    messagesRef, streaming, setStreaming, hasOlder, setHasOlder,
    loadingOlder, setLoadingOlder, olderReqSessionRef, streamingRef, _setStreaming,
    streamAbortRef, refreshChainRef, sessionLoadRef, lastLoadedSessionRef, displayedSessionRef,
    activeSessionRef, setActiveSessionBoth, lastRouteSessionRef, routeSessionId, sessionActiveChecker,
    bgPolling, setBgPolling, bgTasks, setBgTasks, stopping,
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
    setShareMessage, shareDefaultKey, setShareDefaultKey, inputStore, pendingFiles,
    setPendingFiles, inputStoreRef, preview, previewOpen, panelWidthRef,
    panelWidth, setPanelWidth, containerRef, handleResize, handleResizeEnd,
  } = state;
  const {
    fetchAnnotationsFor, handleConsentRespond, handleCleanupRespond, handleAskUserRespond, handleWaitForUserRespond,
    handleRead, handleAnnotationsChange, handleEditContent, handleShare, handleDelete,
    pendingInjected, setPendingInjected, handleInject, handleRemoveInjected, handleQuote,
    handleSendRef, handleCardAction, handleCancelTool, handleActionConfirm, handleLoadOlder,
    handleRefreshSession, handleResume, inputRef, justFinishedRef, chatRootRef,
    historyReadyRef, fullHistorySessionRef, historyGenerationRef, find,
  } = actions;
  // 选模型 → 立刻更新本地 state，并把当前会话的 model 写回后端。
  // 这里跟「点选重名候选」复用的 onModelChange 都走同一条路径；
  // 不在 activeSession 上时不做 PATCH（新会话的 model 会随 createSession 时一起落库）。
  //
  // 竞态保护：用户在会话内快速连点多个候选/下拉选项时，若每个选择都发一个并发
  // PATCH，HTTP 请求到达后端不保证有序，最终落库的可能是较早的选择而非最后一次。
  // 这里用一个 ref 做「最新待落库 + 是否 in-flight」的串行队列——同时最多一个在途请求，
  // 请求期间又选的新值记到 pending，等当前请求完成后再串行发一次，保证后发的永远排最后、
  // 后端最终落库的一定是最后一次点击。内存里 selectedModel 是同步 set，永远是最新值。
  const modelSyncRef = useRef<{ pending: string | null; inFlight: boolean }>({
    pending: null,
    inFlight: false,
  });

  const flushModelSync = useCallback(async () => {
    if (!activeSession) return;
    const s = modelSyncRef.current;
    if (s.inFlight || s.pending === null) return;
    const model = s.pending;
    s.inFlight = true;
    try {
      await updateSessionModel(activeSession, model);
    } catch {
      // PATCH 失败静默：下次进入该会话会重新加载旧值并再次提示重名；
      // 这种场景下重名提示反而是合理的——保留现状即可。
    } finally {
      s.inFlight = false;
      // 等待期间又选了新值 → 再串行发一次，保证最终是最后一次选择。
      if (s.pending !== null) flushModelSync();
    }
  }, [activeSession]);

  const handleModelChange = useCallback((model: string) => {
    setSelectedModel(model);
    modelSyncRef.current.pending = model;
    flushModelSync();
  }, [flushModelSync]);

  const handleSend = async (text: string) => {
    if (!text.trim() && pendingFiles.length === 0) return;
    // 用 ref 读取最新值，避免 state 批处理延迟导致新会话被旧 streaming=true 拦截
    if (streamingRef.current) return;

    const trimmed = text.trim();
    const isBtw = trimmed.toLowerCase().startsWith("/btw ");
    const isReview = trimmed === "/review" || trimmed.startsWith("/review ") || trimmed.startsWith("/review\t");
    if (trimmed.startsWith("/") && !isBtw && !isReview) {
      await handleCommand(trimmed, {
        setMessages, setActiveSession: setActiveSessionBoth, setSessionTitle,
        setSessionUsage, setPendingFiles, setQuote, setStreaming: _setStreaming,
        selectedModel, mode, activeSession,
        navigate: (to, opts) => (opts?.replace ? router.replace(to) : router.push(to)),
      });
      return;
    }

    const btwQuestion = isBtw ? trimmed.slice(4).trim() : null;

    let sessionId = activeSession;
    if (!sessionId) {
      // 竞态修复：用户点击侧边栏会话（/chat/:id）后，fetchSession 还在飞行，
      // activeSession 仍是 null，但 initialSessionId 已经稳定存在。此时发送消息
      // 绝不应该 createSession 新建一条，而要直接复用 initialSessionId。
      if (initialSessionId) {
        sessionId = initialSessionId;
        // 标记 "这个会话别让稍后到达的 fetchSession.then 用旧数据覆盖流式消息"
        justFinishedRef.current = initialSessionId;
        setActiveSessionBoth(initialSessionId);
        // 复用分支会命中上面 fetchSession.then 的 justFinishedRef 短路（直接 return，
        // 跳过 setLoadingSession(false)），这里主动清掉 loading，避免界面卡在骨架屏
        setLoadingSession(false);
      } else {
        try {
          const s = await createSession(selectedModel, mode);
          sessionId = s.id;
          setActiveSessionBoth(s.id);
          const pTitle = placeholderTitle(text);
          setSessionTitle(pTitle);
          window.dispatchEvent(new CustomEvent("session:title-updated", { detail: { sessionId: s.id, title: pTitle } }));
          justFinishedRef.current = s.id;
          // 用 router 导航（replace 语义）而不是 window.history.replaceState：
          // App Router 的 history 由 router 内部维护，直接改 URL 会让 router 的
          // location 与真实 URL 失步 —— 之后点「+」navigate 到它以为自己已在的位置，
          // 就成了空操作（桌面端踩过同一个坑，见 chat-commands.ts 的 /new）。
          router.replace(`/chat/${s.id}/`, { scroll: false });
        } catch (e) {
          // createSession 失败（网络抖动 / 后端 500 / model 参数非法）时给用户明确反馈，
          // 否则 Promise rejection 被静默吞掉，用户只看到"点了没反应"
          setMessages(prev => [...prev, {
            role: "assistant",
            content: `⚠️ 创建会话失败：${e instanceof Error ? e.message : "未知错误"}\n\n请重试，或检查后端服务是否正常。`,
            created_at: Date.now() / 1000,
          }]);
          return;
        }
      }
    }
    let content = isBtw ? (btwQuestion ?? text) : text;
    if (isReview) {
      const target = trimmed.slice(7).trim();
      if (!target) {
        setMessages((prev) => [...prev, {
          role: "assistant",
          content: "用法：`/review <PR/MR 链接或描述>`，例如：`/review https://github.com/foo/bar/pull/123`",
          created_at: Date.now() / 1000,
        }]);
        return;
      }
      content = `帮我 code review：${target}`;
      const ghMatch = target.match(/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/);
      const glMatch = target.match(/gitlab\.com\/([^/]+\/[^/]+)\/-\/merge_requests\/(\d+)/);
      if (ghMatch) {
        const reviewTitle = `PR #${ghMatch[2]} ${ghMatch[1]}`;
        setSessionTitle(reviewTitle);
        if (sessionId) window.dispatchEvent(new CustomEvent("session:title-updated", { detail: { sessionId, title: reviewTitle } }));
      } else if (glMatch) {
        const reviewTitle = `MR !${glMatch[2]} ${glMatch[1]}`;
        setSessionTitle(reviewTitle);
        if (sessionId) window.dispatchEvent(new CustomEvent("session:title-updated", { detail: { sessionId, title: reviewTitle } }));
      }
    }
    const imageFiles = pendingFiles.filter((f) => f.isImage);
    const nonImageFiles = pendingFiles.filter((f) => !f.isImage);

    if (nonImageFiles.length > 0) {
      const fileContext = nonImageFiles.map((f) => `[Uploaded file: ${f.name} at ${f.path}]`).join("\n");
      content = `${fileContext}\n\n${content}`;
    }

    // selectedModel 可能是纯 id 或 provider/id 复合格式（重名模型时前端存复合格式）
    const modelInfo = models.find(
      (m) => m.id === selectedModel || (m.provider ? `${m.provider}/${m.id}` : m.id) === selectedModel
    );
    const visionSupported = modelInfo?.vision !== false;
    let imagesToSend = imageFiles;
    if (imageFiles.length > 0 && !visionSupported) {
      const ok = window.confirm(
        `当前模型「${selectedModel}」不支持图片输入，图片将被忽略，只发送文字。\n\n是否继续？`
      );
      if (!ok) return;
      imagesToSend = [];
    }

    const userMsg: Message = {
      role: "user",
      content,
      files: nonImageFiles.map((f) => ({ name: f.name, path: f.path, rel_path: f.relPath, size: f.size })),
      images: imagesToSend.length > 0 ? imagesToSend : undefined,
      created_at: Date.now() / 1000,
      quote: quote ?? undefined,
    };
    const newMessages = [...messages, userMsg];
    setMessages(newMessages);
    const sentQuote = quote;
    setPendingFiles([]);
    setQuote(null);
    _setStreaming(true);
    streamAbortRef.current?.abort();
    const ac = new AbortController();
    streamAbortRef.current = ac;

    try {
      const chatMessages: ChatMessage[] = await Promise.all(newMessages.map(async (m) => ({
        role: m.role,
        content: m.content,
        // 非图片附件只传元数据（正文留在服务端 uploads/），后端落库时归位到会话目录
        files: m.files && m.files.length > 0 ? m.files : undefined,
        images: m.images ? await Promise.all(m.images.map(pendingFileToImagePayload)) : undefined,
      })));

      if (ac.signal.aborted || streamAbortRef.current !== ac) return;

      // 显式把「当前显示的会话」指派为本次发送的会话：新建会话时 sessionId 先于路由生效，
      // 不指派的话流启动瞬间 ref 仍停在旧值，这个流自己的 chunk 会被守卫误丢。
      displayedSessionRef.current = sessionId;
      await consumeStream(
        streamChat(chatMessages, selectedModel, sessionId, { quote: sentQuote, mode, btw: isBtw, review: isReview, autoConsent, signal: ac.signal }),
        newMessages,
        { setMessages, setConsentRequest, setCleanupConfirm, setAskUserRequest, setWaitForUserRequest, setBgPolling, setSessionTitle, setKernelSessionId, setKernelKind, setSessionUsage, setStopping: (v) => { if (streamAbortRef.current === ac) setStopping(v); }, setStreaming: (v) => { if (streamAbortRef.current === ac) _setStreaming(v); }, setPendingInjected, activeSession: sessionId, isSessionActive: sessionActiveChecker(sessionId) },
        true,
        ac.signal,
      );
    } catch (e) {
      if (ac.signal.aborted || streamAbortRef.current !== ac) return;
      // consumeStream 内部已兜底绝大多数错误并复位 streaming；这里只防
      // 「进入 consumeStream 之前」的抛错（如图片转 base64 失败）——否则
      // streamingRef 永久 true，发送被静默拦截、停止按钮僵尸。
      if ((e as { name?: string })?.name === "AbortError") {
        setStopping(false);
        _setStreaming(false);
        return;
      }
      setMessages(prev => [...prev, {
        role: "assistant",
        content: `⚠️ 发送失败：${e instanceof Error ? e.message : "未知错误"}\n\n请重试。`,
        created_at: Date.now() / 1000,
      }]);
      setStopping(false);
      _setStreaming(false);
    }
  };
  handleSendRef.current = handleSend;

  return { modelSyncRef, flushModelSync, handleModelChange, handleSend };
}

export type ChatSend = ReturnType<typeof useChatSend>;
