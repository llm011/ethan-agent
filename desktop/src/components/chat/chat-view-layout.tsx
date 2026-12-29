import { useState } from "react";

import { fetchSession, stopGeneration, retryNowGeneration, updateSessionMode, pinSession, unpinSession } from "@/lib/api";
import { fetchRecoveryRuns, cancelRecoveryRun, resumeRecoveryRun, dismissRecoveryRun } from "@/lib/api-chat";
import { SupplementDraftRecovery } from "@ethan/shared/chat/supplement-draft-recovery";
import { RunRecoveryPanel } from "@ethan/shared/chat/run-recovery-panel";

import { writeSessionCache } from "@/lib/session-cache";

import { ReadingMode } from "@/components/chat/reading-mode";
import { ShareMode } from "@/components/chat/share-mode";
import { isPersistedId } from "@ethan/shared/chat/history";

import { BackgroundTaskBar } from "@ethan/shared/components/background-task-bar";
import { ChatHeader } from "@/components/chat/chat-header";
import { ConversationFindBox } from "@ethan/shared/chat/conversation-find";

import { MessageList } from "@/components/chat/message-list";
import { ChatInput } from "@/components/chat/chat-input";
import { ComposerImageOverlay } from "@ethan/shared/chat/composer-image-overlay";
import { OnboardingBanner } from "@/components/chat/onboarding-banner";

import { ConsentGate } from "@ethan/shared/chat/consent-card";
import { CleanupConfirmGate } from "@ethan/shared/chat/cleanup-confirm-card";
import { AskUserCard } from "@ethan/shared/chat/ask-user-card";
import { WaitForUserCard } from "@ethan/shared/chat/wait-for-user-card";
import { mapDetailMessages } from "@/components/chat/chat-helpers";

import { PreviewPanel } from "@/components/preview-panel/preview-panel";
import { ResizeHandle } from "@/components/preview-panel/resize-handle";

import type { ChatState } from "./use-chat-state";
import type { ChatActions } from "./use-chat-actions";
import type { ChatSend } from "./use-chat-send";

// 仅对「上游重试倒计时」显示立即重试按钮。文案由后端
// openai_compat._sleep_with_countdown 统一生成，固定含「第 x/y 次重试」；
// Get 笔记提取等其它 bgPolling 状态不含该格式，不能误显示按钮。
const RETRY_COUNTDOWN_RE = /\d+\s*\/\s*\d+\s*次重试/;
const isRetryCountdownMessage = (msg: string | null | undefined): boolean =>
  !!msg && RETRY_COUNTDOWN_RE.test(msg);

function RetryNowButton({ sessionId }: { sessionId: string | null }) {
  const [pending, setPending] = useState(false);
  if (!sessionId) return null;
  return (
    <button
      type="button"
      disabled={pending}
      title="跳过等待，立即重试一次"
      aria-label="立即重试"
      onClick={() => {
        if (pending) return;
        setPending(true);
        // 倒计时可能刚好结束：失败/skipped=false 都静默，横幅马上会被下一个事件更新。
        void retryNowGeneration(sessionId)
          .catch(() => {})
          .finally(() => setPending(false));
      }}
      className="ml-auto shrink-0 rounded-md border border-blue-300 bg-white/70 px-2.5 py-0.5 text-xs font-medium text-blue-700 transition-colors hover:bg-blue-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 disabled:cursor-not-allowed disabled:opacity-60 dark:border-blue-800 dark:bg-blue-900/40 dark:text-blue-200 dark:hover:bg-blue-900/70"
    >
      {pending ? "发送中…" : "立即重试"}
    </button>
  );
}

export function ChatViewLayout({ state, actions, send }: { state: ChatState; actions: ChatActions; send: ChatSend }) {
  const {
    initialSessionId, navigate, pathname, messages, setMessages,
    messagesRef, streaming, setStreaming, serverActiveSessions, hasOlder, setHasOlder,
    loadingOlder, setLoadingOlder, olderReqSessionRef, streamingRef, _setStreaming,
    bgTasks, setBgTasks, bgPolling, setBgPolling, stopping,
    setStopping, activeSession, setActiveSession, sessionTitle, setSessionTitle,
    kernelSessionId, setKernelSessionId, kernelKind, setKernelKind, sessionSource,
    setSessionSource, sessionIsScheduled, sessionPinnedAt, setSessionPinnedAt, pinTogglingRef, sessionUsage,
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
    containerRef, handleResize, handleResizeEnd,
  } = state;
  const {
    fetchAnnotationsFor, handleConsentRespond, handleCleanupRespond, handleAskUserRespond, handleWaitForUserRespond,
    handleRead, handleAnnotationsChange, handleEditContent, handleShare, handleDelete,
    pendingInjected, setPendingInjected, handleInject, fetchPendingImage, rejectedSupplements, recoveryMemoryOnly, updateRejectedSupplement, handleRemoveInjected, handleCancelTool,
    inputRef, handleQuote, handleSendRef, handleCardAction, handleActionConfirm,
    handleLoadOlder, handleRefreshSession, handleResume, justFinishedRef, chatRootRef,
    historyReadyRef, fullHistorySessionRef, historyGenerationRef, find,
  } = actions;
  const {
    modelSyncRef, flushModelSync, handleModelChange, handleSend,
  } = send;
  return (
    <div ref={containerRef} className="flex flex-1 min-h-0">
      <div ref={chatRootRef} className="flex flex-col flex-1 min-w-0 min-h-0">
      <ChatHeader
        sessionId={activeSession}
        title={sessionTitle}
        source={sessionSource}
        isScheduled={sessionIsScheduled}
        usage={sessionUsage}
        schedules={schedules}
        onSchedulesChange={setSchedules}
        pinnedAt={sessionPinnedAt}
        kernelSessionId={kernelSessionId}
        kernelKind={kernelKind}
        onTitleChange={setSessionTitle}
        onTogglePin={async () => {
          if (!activeSession || pinTogglingRef.current) return;
          pinTogglingRef.current = true;
          try {
            if (sessionPinnedAt > 0) {
              await unpinSession(activeSession);
              setSessionPinnedAt(0);
            } else {
              await pinSession(activeSession);
              setSessionPinnedAt(Date.now() / 1000);
            }
            window.dispatchEvent(new CustomEvent("session:pin-updated"));
          } catch (e) {
            console.error("toggle pin failed:", e);
          } finally {
            pinTogglingRef.current = false;
          }
        }}
        onReloadChat={activeSession ? () => {
          const sid = activeSession;
          setLoadingSession(true);
          setMessages([]);
          fetchSession(sid).then((detail) => {
            writeSessionCache(sid, detail);
            setLoadingSession(false);
            setSessionTitle(detail.title || "");
            setSessionSource(detail.source || "web");
            setSessionPinnedAt(detail.pinned_at || 0);
            const loaded = mapDetailMessages(detail);
            setMessages(loaded);
            fetchAnnotationsFor(loaded);
            setSelectedModel(detail.model);
            setMode(detail.mode || "");
            const historicUsage = detail.messages
              .filter((m: any) => m.role === "assistant" && m.usage)
              .reduce((acc: any, m: any) => ({
                input: acc.input + (m.usage.input || 0),
                output: acc.output + (m.usage.output || 0),
                cache: acc.cache + (m.usage.cache || 0),
              }), { input: 0, output: 0, cache: 0 });
            setSessionUsage(historicUsage);
          }).catch(() => {
            setLoadingSession(false);
          });
        } : undefined}
      />

      <ConversationFindBox find={find} />
      <RunRecoveryPanel
        key={initialSessionId ?? activeSession ?? "new"}
        sessionId={initialSessionId ?? activeSession}
        deps={{ fetchRecoveryRuns, cancelRecoveryRun, resumeRecoveryRun, dismissRecoveryRun, onUpdate: handleRefreshSession }}
      />

      {/* 后台任务条：这些任务的会话不在侧边栏/全部会话里，从主会话这里进详情 */}
      <BackgroundTaskBar
        tasks={bgTasks.filter(t => t.status === "running" || t.status === "done" || t.status === "error").slice(0, 6)}
        onOpen={(id) => navigate(`/chat/${id}`)}
        onOpenCenter={() => navigate("/background-tasks")}
      />

      {loadingSession && messages.length === 0 ? (
        <div className='flex-1 overflow-y-auto p-4'>
          <div className='max-w-3xl mx-auto space-y-6'>
            <div className='flex justify-start gap-2'>
              <div className='h-7 w-7 rounded-full bg-muted animate-pulse' />
              <div className='max-w-[80%] space-y-2'>
                <div className='h-4 w-64 rounded bg-muted animate-pulse' />
                <div className='h-4 w-48 rounded bg-muted animate-pulse' />
              </div>
            </div>
            <div className='flex justify-end'>
              <div className='h-20 w-72 rounded-2xl bg-muted animate-pulse' />
            </div>
            <div className='flex justify-start gap-2'>
              <div className='h-7 w-7 rounded-full bg-muted animate-pulse' />
              <div className='max-w-[80%] space-y-2'>
                <div className='h-4 w-56 rounded bg-muted animate-pulse' />
                <div className='h-4 w-40 rounded bg-muted animate-pulse' />
                <div className='h-4 w-52 rounded bg-muted animate-pulse' />
              </div>
            </div>
          </div>
        </div>
      ) : (
      <MessageList
        find={find}
        key={activeSession ?? "new"}
        messages={messages}
        bottomOverlay={<ComposerImageOverlay files={pendingFiles} onFilesChange={setPendingFiles} />}
        streaming={streaming || !!bgPolling}
        sessionId={activeSession}
        onQuote={handleQuote}
        onCardAction={handleCardAction}
        onRead={handleRead}
        onShare={handleShare}
        onDelete={handleDelete}
        onInject={handleInject}
        pendingInjected={pendingInjected}
        fetchPendingImage={fetchPendingImage}
        onRemoveInjected={handleRemoveInjected}
        onCancelTool={handleCancelTool}
        onActionConfirm={handleActionConfirm}
        onResume={handleResume}
        onRefresh={handleRefreshSession}
        onLoadOlder={handleLoadOlder}
        hasOlder={hasOlder}
        loadingOlder={loadingOlder}
        annotationsByMessage={annotationsByMessage}
      />
      )}

      {bgPolling && (
        <div className="max-w-3xl mx-auto w-full px-4 py-2">
          <div className="flex items-center gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-700 dark:border-blue-900 dark:bg-blue-950 dark:text-blue-300">
            <span className="inline-block h-2 w-2 shrink-0 animate-pulse rounded-full bg-blue-500" />
            <span className="min-w-0">{bgPolling}</span>
            {isRetryCountdownMessage(bgPolling) && <RetryNowButton sessionId={activeSession} />}
          </div>
        </div>
      )}

      <ReadingMode
        key={readingMessage?.id ?? "closed"}
        open={readingMessage != null}
        message={readingMessage}
        annotations={readingMessage && isPersistedId(readingMessage.id) ? (annotationsByMessage[readingMessage.id] ?? []) : []}
        sessionId={activeSession ?? undefined}
        onClose={() => setReadingMessage(null)}
        onChange={handleAnnotationsChange}
        onEditContent={readingMessage && isPersistedId(readingMessage.id) ? (content) => handleEditContent(readingMessage.id as number, content) : undefined}
      />

      <ShareMode
        key={shareDefaultKey ?? "share-closed"}
        open={shareMessage != null}
        messages={messages}
        defaultSelectedKey={shareDefaultKey}
        onClose={() => setShareMessage(null)}
      />

      {/* 空白输入栏区域不拦截点击；提示卡片和输入控件保留各自命中区。 */}
      <div className="pointer-events-none">
        <div className="contents pointer-events-auto">
          {showOnboarding && (
            <div className="max-w-3xl mx-auto px-4 pt-3">
              <OnboardingBanner onDismiss={() => setShowOnboarding(false)} />
            </div>
          )}
          <ConsentGate
            request={consentRequest}
            expired={consentExpired}
            onRespond={handleConsentRespond}
            onDismiss={() => setConsentRequest(null)}
          />
          <CleanupConfirmGate request={cleanupConfirm} onRespond={handleCleanupRespond} />
          {askUserRequest && (
            <div className="max-w-3xl mx-auto px-4 pb-2">
              <AskUserCard request={askUserRequest} onRespond={handleAskUserRespond} />
            </div>
          )}
          {waitforUserRequest && (
            <div className="max-w-3xl mx-auto px-4 pb-2">
              <WaitForUserCard request={waitforUserRequest} onRespond={handleWaitForUserRespond} />
            </div>
          )}
          {rejectedSupplements.length > 0 && (recoveryMemoryOnly || (!streaming && !bgPolling)) && (
            <SupplementDraftRecovery
              supplements={rejectedSupplements}
              memoryOnly={recoveryMemoryOnly}
              onDiscard={updateRejectedSupplement}
            />
          )}
        </div>
        <ChatInput
          streaming={streaming}
          serverRunning={!!activeSession && serverActiveSessions.has(activeSession)}
          models={models}
          selectedModel={selectedModel}
          pendingFiles={pendingFiles}
          quote={quote}
          inputRef={inputRef}
          onModelChange={handleModelChange}
          onSend={handleSend}
          onStop={() => {
            if (activeSession && !stopping) {
              setStopping(true);
              setConsentRequest(null);
              stopGeneration(activeSession)
                .catch(() => {})
                .finally(() => {
                  // 本端有 SSE 时由流结束复位；其它端发起的任务本端没有 SSE，
                  // 停止请求返回后自己复位，避免按钮永远卡在「正在停止…」。
                  // （若本端确在流式中，流结束后 setStopping(false) 会再写一次，无害）
                  setStopping(false);
                });
            }
          }}
          stopping={stopping}
          onFilesChange={setPendingFiles}
          sessionId={activeSession}
          onQuoteCancel={() => setQuote(null)}
          modes={modes}
          mode={mode}
          onModeChange={(m) => {
            setMode(m);
            if (activeSession) {
              updateSessionMode(activeSession, m).catch(() => {});
            }
          }}
          autoConsent={autoConsent}
          onAutoConsentChange={handleAutoConsentChange}
          draft={inputStore.draft}
          onDraftChange={inputStore.setDraft}
          queue={inputStore.queue}
          onQueueSend={(text, images) => inputStore.addToQueue(text, images)}
          onQueueRemove={inputStore.removeFromQueue}
          onQueueEdit={inputStore.editInQueue}
          onQueueReorder={inputStore.reorderQueue}
        />
      </div>
    </div>

      {previewOpen && (
        <>
          <ResizeHandle onResize={handleResize} onResizeEnd={handleResizeEnd} />
          <div className="shrink-0 h-full overflow-hidden" style={{ width: `${panelWidth}%` }}>
            <PreviewPanel />
          </div>
        </>
      )}
    </div>
  );
}
