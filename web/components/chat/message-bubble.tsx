"use client";

import { useState, useEffect, useRef, useCallback, memo } from "react";
import Image from "next/image";
import { Quote as QuoteIcon, BookOpen as BookOpenIcon, Share2 as ShareIcon, Plus as PlusIcon, Send as SendIcon, Trash2 as TrashIcon, X as XIcon, RefreshCw as RefreshCwIcon } from "lucide-react";
import { ToolTimeline } from "@ethan/shared/components/tool-timeline";
import { ThinkingIndicator, hasVisibleText } from "@ethan/shared/components/thinking-indicator";
import { SwimlaneDiagram } from "@ethan/shared/components/swimlane-diagram";
import { isPersistedId, makeTempId } from "@ethan/shared/chat/history";
import { fmtTokens, formatEpochDateTime } from "@/lib/utils";
import { A2uiCard } from "./a2ui-card";
import { McpAppView } from "./mcp-app-view";
import { MarkdownContent } from "./markdown";
import { Lightbox, type LightboxImage } from "./lightbox";
import { ImageGallery, type ImageCard } from "./image-gallery";
import { type SearchResultCard } from "./search-card-carousel";
import { FileCardView, ImageFileGrid, isImageFileCard, type FileCard } from "./file-card";
import { ChatFiles } from "@ethan/shared/chat/attachment-list";
import { usePreview } from "@/components/preview-panel/preview-context";
import { applyHighlights } from "@/lib/highlight";
import { fetchMessageIntermediate, fetchToolRaw } from "@/lib/api-sessions";
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from "@ethan/shared/ui/tooltip";
import { Button } from "@ethan/shared/ui/button";
import { ActionConfirmBar } from "@ethan/shared/chat/action-confirm-bar";
import { UserAvatar } from "@ethan/shared/chat/user-avatar";
import { useUserIdentity } from "@ethan/shared/chat/use-user-identity";
import { ChatStatusBanner } from "@ethan/shared/chat/status-banner";
import type { CardData, Message } from "@ethan/shared/chat/types";
import { assetUrl, fetchUserIdentity } from "@/lib/api";
import type { Annotation } from "@/lib/api";
import type { SubmitSupplement } from "@ethan/shared/chat/use-rejected-supplements";
import { ComposerTextarea, isSupplementSubmitKey } from "@ethan/shared/chat/composer-textarea";

const URL_RE = /https?:\/\/[^\s<>"')\]\u0000-\u001f\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+/g;

function shortenUrl(url: string): string {
  try {
    const u = new URL(url);
    const host = u.host;
    const rest = url.slice(url.indexOf(host) + host.length);
    if (rest.length <= 10) return host + rest;
    return host + "..." + rest.slice(-10);
  } catch {
    return url.length > 40 ? url.slice(0, 20) + "..." + url.slice(-10) : url;
  }
}

function LinkifiedText({ text }: { text: string }) {
  const parts: (string | { url: string; key: number })[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  URL_RE.lastIndex = 0;
  while ((match = URL_RE.exec(text)) !== null) {
    if (match.index > lastIndex) parts.push(text.slice(lastIndex, match.index));
    parts.push({ url: match[0], key: key++ });
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < text.length) parts.push(text.slice(lastIndex));
  if (key === 0) return <>{text}</>;
  return (
    <>
      {parts.map((p) =>
        typeof p === "string" ? p : (
          <a
            key={p.key}
            href={p.url}
            target="_blank"
            rel="noopener noreferrer"
            title={p.url}
            className="underline text-primary hover:opacity-80 break-all"
          >
            {shortenUrl(p.url)}
          </a>
        )
      )}
    </>
  );
}

// 按 card.type 分发到 SearchCardCarousel / ImageGallery / FileCardView
// 搜索结果卡片已移入工具时间线详情展示，这里只渲染图片 / 文件卡片
function CardRenderer({ cards, sessionId }: { cards: CardData[]; sessionId?: string | null }) {
  const images = cards.filter((c): c is ImageCard => c.type === "image");
  const allFiles = cards.filter((c): c is FileCard => c.type === "file");
  const imageFiles = allFiles.filter(isImageFileCard);
  const otherFiles = allFiles.filter((f) => !isImageFileCard(f));
  if (images.length === 0 && allFiles.length === 0) return null;
  return (
    <div className="not-prose mt-2 mb-2 space-y-2">
      {images.length > 0 && <ImageGallery cards={images} />}
      {imageFiles.length > 0 && <ImageFileGrid cards={imageFiles} sessionId={sessionId} />}
      {otherFiles.map((f, i) => (
        <FileCardView key={`${f.path}-${i}`} card={f} sessionId={sessionId} />
      ))}
    </div>
  );
}

// 运行中「补充信息」输入框：点击按钮内联展开（非弹窗），提交后塞入当前 run 的 inbox，
// agent loop 下一轮调模型前会 append 到 working 末尾（prompt 结尾）。
function InjectBox({ onInject, onOpenChange }: { onInject: SubmitSupplement; onOpenChange?: (open: boolean) => void }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const submissionId = useRef<string | undefined>(undefined);
  const [status, setStatus] = useState<{ kind: "ok" | "err"; msg: string } | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  // 自动调整高度
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`;
  }, [text, open]);

  // 状态提示自动消失
  useEffect(() => {
    if (!status) return;
    const t = setTimeout(() => setStatus(null), status.kind === "ok" ? 2500 : 5000);
    return () => clearTimeout(t);
  }, [status]);

  useEffect(() => {
    onOpenChange?.(open);
    if (open) taRef.current?.focus();
  }, [open, onOpenChange]);

  const handleSubmit = async () => {
    const content = text.trim();
    if (!content || sendingRef.current) return;
    sendingRef.current = true;
    setSending(true);
    setStatus(null);
    try {
      const res = await onInject(content, text, submissionId.current ??= makeTempId());
      if (res.ok) {
        submissionId.current = undefined;
        setText("");
        setStatus({ kind: "ok", msg: "已加入上下文，下一轮调用模型时读取" });
      } else {
        setStatus({ kind: "err", msg: res.error || "提交失败" });
      }
    } catch (e) {
      setStatus({ kind: "err", msg: e instanceof Error ? e.message : "提交失败" });
    } finally {
      sendingRef.current = false;
      setSending(false);
    }
  };

  if (!open) {
    return (
      <Button
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
        title="给运行中的任务补充信息，下一轮调用模型时读取"
        className="h-auto shrink-0 gap-1 rounded-full border-primary/25 bg-primary/[0.07] px-2 py-0.5 text-[11px] font-medium text-primary/80 hover:border-primary/40 hover:bg-primary/[0.14] hover:text-primary"
      >
        <PlusIcon className="h-3 w-3" /> 补充信息
      </Button>
    );
  }

  return (
    <div className="my-1 w-full basis-full rounded-lg border border-primary/25 bg-primary/[0.04] px-2.5 py-1.5 has-[textarea:focus]:outline-2 has-[textarea:focus]:-outline-offset-1 has-[textarea:focus]:outline-ring">
      <ComposerTextarea
        ref={taRef}
        aria-label="补充信息"
        readOnly={sending}
        className="text-sm resize-none leading-relaxed field-sizing-fixed"
        style={{ minHeight: "2.2em" }}
        rows={2}
        placeholder="补充一些信息给运行中的任务…（Enter 提交，Shift+Enter 换行）"
        value={text}
        onChange={(e) => {
          // Editing creates a new submission; only an unchanged retry may clear its failed entry.
          submissionId.current = undefined;
          setText(e.target.value);
        }}
        onKeyDown={(e) => {
          if (!isSupplementSubmitKey(e)) return;
          e.preventDefault();
          if (!e.repeat) void handleSubmit();
        }}
      />
      <div className="flex justify-between items-center mt-1 gap-1.5">
        <div className="text-xs min-h-[1em]">
          {status && (
            <span role={status.kind === "err" ? "alert" : "status"} className={status.kind === "ok" ? "text-green-600/70 dark:text-green-400/70" : "text-red-600/70 dark:text-red-400/70"}>
              {status.kind === "ok" ? "✓ " : "⚠ "}{status.msg}
            </span>
          )}
        </div>
        <div className="flex gap-1.5">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => { setOpen(false); setStatus(null); }}
            className="h-auto rounded px-2 py-0.5 text-xs font-normal text-muted-foreground hover:bg-muted transition-colors"
            disabled={sending}
          >
            收起
          </Button>
          <Button
            size="sm"
            onClick={handleSubmit}
            className="h-auto gap-1 rounded px-2.5 py-0.5 text-xs transition-colors aria-disabled:opacity-50"
            disabled={sending || !text.trim()}
            focusableWhenDisabled
          >
            <SendIcon className="h-3 w-3" />
            提交
          </Button>
        </div>
      </div>
    </div>
  );
}

// 统一走共享防御格式化：后端契约是 epoch 秒；缺失/非法值返回空串，不渲染 NaN。
function formatTime(ts?: number | string | null) {
  return formatEpochDateTime(ts);
}

// 毫秒 → 紧凑时长：999ms 以下显示 ms，1 分钟内显示 1 位小数秒，超过则 XmYs
function fmtDur(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.floor(ms / 60000)}m${Math.round((ms % 60000) / 1000)}s`;
}

// CommonMark 规定 ** 紧内侧不能有空格，否则不渲染加粗。
// 此函数去掉 AI 生成文本中 ** 内侧的多余空白，修复渲染。
function fixBold(text: string): string {
  return text.replace(/\*\*[ \t]*((?:[^*\n]|\*(?!\*))+?)[ \t]*\*\*/g, (_, inner) => {
    const trimmed = inner.trim();
    return trimmed ? `**${trimmed}**` : `**${inner}**`;
  });
}


interface MessageBubbleProps {
  msg: Message;
  isStreaming: boolean;
  isLast: boolean;
  sessionId?: string | null;
  onQuote?: (msg: Message) => void;
  onCardAction?: (text: string) => void;
  onRead?: (msg: Message) => void;
  onShare?: (msg: Message) => void;
  onDelete?: (msg: Message) => void;
  onInject?: SubmitSupplement;
  pendingInjected?: { id: string; content: string }[];
  onRemoveInjected?: (injId: string) => void;
  onCancelTool?: (toolCallId: string) => void;
  onActionConfirm?: (message: string) => void;
  onResume?: (msg: Message) => void;
  onRefresh?: () => void;
  annotations?: Annotation[];
  /** 归档预览等只读场景注入的取数器；默认走主库接口。 */
  fetchIntermediate?: (sessionId: string, messageId: number) => Promise<string>;
  fetchToolRaw?: (sessionId: string, messageId: number, index: number, field?: "args" | "result" | "both", toolCallId?: string) => Promise<{ args?: string; result?: string }>;
}

export function MessageBubbleInner({ msg, isStreaming, isLast, sessionId, onQuote, onCardAction, onRead, onShare, onDelete, onInject, pendingInjected, onRemoveInjected, onCancelTool, onActionConfirm, onResume, onRefresh, annotations, fetchIntermediate: fetchIntermediateProp, fetchToolRaw: fetchToolRawProp }: MessageBubbleProps) {
  const [highlightedStep, setHighlightedStep] = useState<number | undefined>(undefined);
  const [injectOpen, setInjectOpen] = useState(false);
  // 思考过程（thought）默认展开，用户可手动折叠
  const [thoughtOpen, setThoughtOpen] = useState(true);
  // 过程记录（intermediateOutput）默认折叠：流式中展开显示，出结果后自动折叠
  const [processOpen, setProcessOpen] = useState(false);
  const [intermediateOpen, setIntermediateOpen] = useState(false);
  const [intermediateLoading, setIntermediateLoading] = useState(false);
  const [intermediateContent, setIntermediateContent] = useState<string | null>(msg.intermediateContent || null);
  const [intermediateError, setIntermediateError] = useState<string | null>(msg.intermediateError || null);
  const contentRef = useRef<HTMLDivElement>(null);
  // 统一的时间显示文本：空串表示无有效时间。用它做渲染守卫，
  // 避免 `{msg.created_at && ...}` 在 created_at === 0 时把 "0" 直接渲染成文本。
  const timeLabel = formatTime(msg.created_at);
  // 后台会话（定时任务等）执行中无 SSE 可连：「任务执行中」占位条支持手动刷新 + 5s 自动拉取
  const showRunningPlaceholder =
    msg.role === "assistant" && msg.status === "running" && !msg.content && !isStreaming && isLast;
  const [refreshing, setRefreshing] = useState(false);
  const onRefreshRef = useRef(onRefresh);
  onRefreshRef.current = onRefresh;
  const manualRefresh = useCallback(() => {
    if (!onRefreshRef.current || refreshing) return;
    setRefreshing(true);
    Promise.resolve(onRefreshRef.current()).finally(() => setRefreshing(false));
  }, [refreshing]);
  useEffect(() => {
    if (!showRunningPlaceholder) return;
    const timer = window.setInterval(() => {
      if (!refreshing) onRefreshRef.current?.();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [showRunningPlaceholder, refreshing]);
  // 侧边预览面板：附件 md/html 与「产物文件」共用同一面板
  const preview = usePreview();
  // 用户附带的图片点击放大用的 Lightbox 状态
  const [userImages, setUserImages] = useState<LightboxImage[]>([]);
  const [userImageIndex, setUserImageIndex] = useState(0);
  const [userLightboxOpen, setUserLightboxOpen] = useState(false);
  // 用户头像/显示名。走缓存 + 多实例共享同一 key，列表里几十条气泡只会打一次接口。
  const { identity: userIdentity } = useUserIdentity(fetchUserIdentity);

  // 把已保存的标注以「淡显」方式画回气泡正文（阅读模式是完整强度）。
  useEffect(() => {
    if (msg.role !== "assistant" || !contentRef.current) return;
    const spans = !isStreaming && annotations && annotations.length > 0
      // 过滤空元素：后端/本地状态里偶尔会有空洞（splice 后未压缩等），
      // 直接 map 会在 a.color 上抛 Cannot read properties of undefined。
      ? annotations.filter(Boolean).map((a) => ({ id: a.id, type: a.type, color: a.color, start: a.start, end: a.end, note: a.note }))
      : [];
    applyHighlights(contentRef.current, spans, true);
  }, [annotations, msg.content, isStreaming, msg.role]);

  const loadIntermediate = async () => {
    // 必须是落库后的数字 id：流式占位消息的 tmp id 发出去会被后端当非法参数拒掉
    if (!sessionId || !isPersistedId(msg.id) || !msg.intermediateBlobId || intermediateLoading || intermediateContent) return;
    setIntermediateLoading(true);
    setIntermediateError(null);
    try {
      const content = await (fetchIntermediateProp ?? fetchMessageIntermediate)(sessionId, msg.id);
      setIntermediateContent(content);
    } catch (e) {
      setIntermediateError(e instanceof Error ? e.message : "过程记录加载失败");
    } finally {
      setIntermediateLoading(false);
    }
  };

  return (
    <TooltipProvider delay={0}>
    <div className={`group flex ${msg.role === "user" ? "justify-end" : "justify-start"} gap-2`}>
      {msg.role === "assistant" && (
        <div className="flex-shrink-0 mt-1">
          <Image src={`${process.env.NEXT_PUBLIC_BASE_PATH || ''}/logo-avatar.png`} alt="Ethan" width={28} height={28} className="rounded-full" />
        </div>
      )}
      {/* 用户侧头像：与 assistant 侧 logo 对称（同一尺寸/同一 mt-1 基线），
          让「我」和 Ethan 在视觉上等价。放在气泡右侧 —— 与 justify-end 同向。 */}
      {msg.role === "user" && (
        <div className="flex-shrink-0 mt-1 order-last">
          <UserAvatar
            url={userIdentity.avatar_url}
            name={userIdentity.display_name}
            resolveUrl={(p) => assetUrl(p)}
          />
        </div>
      )}
      <div className="relative max-w-[90%] md:max-w-[85%]">
        {/* 悬浮引用按钮 */}
        {onQuote && !isStreaming && (
          <Tooltip>
            <TooltipTrigger
              render={
                <Button
                  variant="outline"
                  size="icon-xs"
                  onClick={(e) => { e.stopPropagation(); onQuote(msg); }}
                  className={`absolute -top-2 ${msg.role === "user" ? "-left-7" : "-right-7"} size-6 rounded-md bg-muted text-muted-foreground opacity-0 hover:bg-accent hover:text-foreground group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity`}
                />
              }
            >
              <QuoteIcon className="h-3 w-3" />
            </TooltipTrigger>
            <TooltipContent side={msg.role === "user" ? "left" : "right"}>引用此消息</TooltipContent>
          </Tooltip>
        )}
        {/* 悬浮阅读按钮（仅 assistant 且已有稳定 id） */}
        {msg.role === "assistant" && onRead && !isStreaming && isPersistedId(msg.id) && (
          <Tooltip>
            <TooltipTrigger
              render={
                <Button
                  variant="outline"
                  size="icon-xs"
                  onClick={(e) => { e.stopPropagation(); onRead(msg); }}
                  className="absolute -top-2 -right-14 size-6 rounded-md bg-muted text-muted-foreground opacity-0 hover:bg-accent hover:text-foreground group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity"
                />
              }
            >
              <BookOpenIcon className="h-3 w-3" />
            </TooltipTrigger>
            <TooltipContent side="right">阅读模式（可标注 / 划线 / 批注）</TooltipContent>
          </Tooltip>
        )}
        {/* 悬浮分享按钮（两个角色都有）：user 侧排在引用左边，assistant 侧排在阅读左边 */}
        {onShare && !isStreaming && (
          <Tooltip>
            <TooltipTrigger
              render={
                <Button
                  variant="outline"
                  size="icon-xs"
                  onClick={(e) => { e.stopPropagation(); onShare(msg); }}
                  className={`absolute -top-2 ${
                    msg.role === "user"
                      ? "-left-14"
                      : onRead && isPersistedId(msg.id)
                        ? "-right-21"
                        : "-right-14"
                  } size-6 rounded-md bg-muted text-muted-foreground opacity-0 hover:bg-accent hover:text-foreground group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity`}
                />
              }
            >
              <ShareIcon className="h-3 w-3" />
            </TooltipTrigger>
            <TooltipContent side={msg.role === "user" ? "left" : "right"}>分享这条消息</TooltipContent>
          </Tooltip>
        )}
        {/* 悬浮删除按钮（两个角色都有，排在分享后面）：删除后消息从会话消失，后续上下文不再带上 */}
        {onDelete && !isStreaming && (
          <Tooltip>
            <TooltipTrigger
              render={
                <Button
                  variant="outline"
                  size="icon-xs"
                  onClick={(e) => { e.stopPropagation(); onDelete(msg); }}
                  className={`absolute -top-2 ${
                    msg.role === "user"
                      ? "-left-21"
                      : onRead && isPersistedId(msg.id)
                        ? "-right-28"
                        : "-right-21"
                  } size-6 rounded-md bg-muted text-muted-foreground opacity-0 hover:bg-accent hover:text-destructive group-hover:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity`}
                />
              }
            >
              <TrashIcon className="h-3 w-3" />
            </TooltipTrigger>
            <TooltipContent side={msg.role === "user" ? "left" : "right"}>删除这条消息（从会话移除，不再带入上下文）</TooltipContent>
          </Tooltip>
        )}
        <div
          className={`rounded-2xl px-4 py-3 break-words ${
            msg.role === "user"
              ? "bg-primary/10 text-foreground"
              : "bg-muted prose prose-sm dark:prose-invert max-w-none"
          }`}
        >
          {msg.role === "user" ? (
            <>
              {/* 气泡顶部的名字：只在设置过显示名时出现，未设置时保持原样不占位，
                  避免老用户的气泡凭空多一行空白。 */}
              {userIdentity.display_name && (
                <div className="text-[11px] font-medium opacity-60 mb-1">
                  {userIdentity.display_name}
                </div>
              )}
              {msg.quote && (
                <div className="mb-1.5 pl-2 border-l-2 border-foreground/30 text-xs opacity-80">
                  <div className="font-medium opacity-70">
                    {msg.quote.role === "user" ? "引用 我" : "引用 Ethan"}
                  </div>
                  <p className="truncate opacity-70">{msg.quote.content.replace(/\n/g, " ")}</p>
                </div>
              )}
              {msg.files && msg.files.length > 0 && (
                // 与产物文件一致：md/html 侧边预览、图片开全局 Lightbox、其余直接下载
                <ChatFiles
                  files={msg.files}
                  getUrl={(relPath) => assetUrl(`assets/uploads/${relPath}`)}
                  onPreview={({ name, path, relPath, kind }) =>
                    preview.open({ path, filename: name, kind, sessionId, assetRelPath: relPath })
                  }
                  onPreviewImage={({ url, title }) => {
                    setUserImages([{ url, title }]);
                    setUserImageIndex(0);
                    setUserLightboxOpen(true);
                  }}
                  onDownload={({ name, url }) => {
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = name;
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                  }}
                />
              )}
              {msg.images && msg.images.length > 0 && (
                <div className="flex gap-1.5 flex-wrap mb-1.5">
                  {msg.images.map((img, j) => (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      key={j}
                      src={img.dataUrl}
                      alt=""
                      className="max-h-48 max-w-xs rounded-lg object-contain border border-foreground/15 cursor-zoom-in"
                      onClick={() => {
                        setUserImages(msg.images!.map((im) => ({ url: im.dataUrl || "", title: im.name })));
                        setUserImageIndex(j);
                        setUserLightboxOpen(true);
                      }}
                    />
                  ))}
                </div>
              )}
              <p className="whitespace-pre-wrap"><LinkifiedText text={msg.content.replace(/^(\[Uploaded file: [^\]]+\]\n)+\n?/, '')} /></p>
              {timeLabel && (
                <div className="text-[10px] opacity-40 mt-1 text-right">
                  {timeLabel}
                </div>
              )}
            </>
          ) : (
          <>
            {msg.thought && (
              <details className="mb-2 border border-border/50 bg-background/50 rounded-lg overflow-hidden group" open={thoughtOpen} onToggle={(e) => setThoughtOpen(e.currentTarget.open)}>
                <summary className="px-3 py-1.5 text-xs text-muted-foreground font-medium cursor-pointer hover:bg-background/80 flex items-center transition-colors list-none select-none">
                  <span className="opacity-70 group-open:opacity-100 transition-opacity">🤔 思考过程</span>
                </summary>
                <div className="px-3 py-2 text-xs text-muted-foreground opacity-80 border-t border-border/50 bg-background/30 whitespace-pre-wrap leading-relaxed">
                  {msg.thought}
                </div>
              </details>
            )}
            {msg.toolSteps && msg.toolSteps.length > 0 && (
              <ToolTimeline
                steps={msg.toolSteps}
                defaultExpanded={msg.toolsExpanded ?? false}
                highlightIndex={highlightedStep}
                messageCards={msg.cards?.filter((c): c is SearchResultCard => c.type === "search_result")}
                onCancelTool={isStreaming && isLast ? onCancelTool : undefined}
                sessionId={sessionId ?? undefined}
                messageId={msg.id}
                fetchToolRaw={fetchToolRawProp ?? fetchToolRaw}
              />
            )}
            {msg.toolSteps && msg.toolSteps.length > 0 && msg.toolSteps.some(s => s.entity_type) && (
              <SwimlaneDiagram steps={msg.toolSteps} matchedSkills={msg.matchedSkills} onStepClick={setHighlightedStep} />
            )}
            {msg.intermediateOutput ? (
              isStreaming && isLast ? (
                <div className="mb-2 rounded-lg border border-border/50 bg-background/30 px-3 py-2 process-record">
                  <div className="text-xs font-medium text-muted-foreground mb-1.5">📝 过程记录</div>
                  <MarkdownContent content={msg.intermediateOutput} />
                </div>
              ) : (
                <details
                  className="mb-2 border border-border/50 bg-background/50 rounded-lg overflow-hidden group"
                  open={processOpen}
                  onToggle={(e) => setProcessOpen(e.currentTarget.open)}
                >
                  <summary className="px-3 py-1.5 text-xs text-muted-foreground font-medium cursor-pointer hover:bg-background/80 flex items-center transition-colors list-none select-none">
                    <span className="opacity-70 group-open:opacity-100 transition-opacity">📝 过程记录</span>
                  </summary>
                  <div className="px-3 py-2 border-t border-border/50 bg-background/30 process-record">
                    <MarkdownContent content={msg.intermediateOutput} />
                    <Button variant="ghost" size="sm" onClick={() => setProcessOpen(false)} className="mt-2 h-auto rounded px-0 py-0 text-xs font-normal text-muted-foreground hover:bg-transparent hover:text-foreground transition-colors">收起 ↑</Button>
                  </div>
                </details>
              )
            ) : msg.intermediateBlobId ? (
              <details
                className="mb-2 border border-border/50 bg-background/50 rounded-lg overflow-hidden group"
                open={intermediateOpen}
                onToggle={(e) => {
                  const open = e.currentTarget.open;
                  setIntermediateOpen(open);
                  if (open) void loadIntermediate();
                }}
              >
                <summary className="px-3 py-1.5 text-xs text-muted-foreground font-medium cursor-pointer hover:bg-background/80 flex items-center transition-colors list-none select-none">
                  <span className="opacity-70 group-open:opacity-100 transition-opacity">📝 过程记录</span>
                </summary>
                <div className="px-3 py-2 border-t border-border/50 bg-background/30 process-record">
                  {intermediateLoading ? (
                    <div className="space-y-2 animate-pulse">
                      <div className="h-3 w-24 rounded bg-muted" />
                      <div className="h-3 w-full rounded bg-muted" />
                      <div className="h-3 w-5/6 rounded bg-muted" />
                      <div className="h-3 w-4/6 rounded bg-muted" />
                    </div>
                  ) : intermediateError ? (
                    <div className="text-xs text-destructive/80">⚠️ {intermediateError}</div>
                  ) : intermediateContent ? (
                    <MarkdownContent content={intermediateContent} />
                  ) : (
                    <div className="text-xs text-muted-foreground/70">已保存 · 点击展开加载</div>
                  )}
                  {intermediateContent && (
                    <Button variant="ghost" size="sm" onClick={() => setIntermediateOpen(false)} className="mt-2 h-auto rounded px-0 py-0 text-xs font-normal text-muted-foreground hover:bg-transparent hover:text-foreground transition-colors">收起 ↑</Button>
                  )}
                </div>
              </details>
            ) : null}
            {isStreaming && isLast && !hasVisibleText(msg.content) ? (
              // 还没有任何可见正文：在气泡起始位置放统一的思考指示（三点+文案），
              // 不渲染空 Markdown（会撑出大空泡），也不再在底部放一根孤光标。
              <ThinkingIndicator />
            ) : (
              <MarkdownContent ref={contentRef} content={msg.content} streaming={isStreaming && isLast} />
            )}
            {msg.a2ui && msg.a2ui.length > 0 && (
              <A2uiCard surfaces={msg.a2ui} onAction={onCardAction} />
            )}
            {msg.mcpApps && msg.mcpApps.length > 0 && (
              <McpAppView apps={msg.mcpApps} />
            )}
            {/* 运行中「补充信息」待处理区：展示在内容输出下方，未被消费前可删除。 */}
            {isStreaming && isLast && pendingInjected && pendingInjected.length > 0 && (
              <div className="mt-2 mb-1 rounded-lg border border-border/50 bg-background/30 px-3 py-2 space-y-1.5">
                <div className="text-xs font-medium text-muted-foreground">📨 待处理的补充信息</div>
                {pendingInjected.map((pi) => (
                  <div key={pi.id} className="flex items-start gap-2 text-xs text-muted-foreground bg-background/60 rounded-md px-2 py-1.5">
                    <span className="whitespace-pre-wrap break-words flex-1 leading-relaxed">{pi.content}</span>
                    {onRemoveInjected && (
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        onClick={() => onRemoveInjected(pi.id)}
                        className="mt-0.5 size-auto h-4 w-4 shrink-0 rounded p-0 text-inherit opacity-40 hover:bg-transparent hover:opacity-100 transition-opacity"
                        title="删除（模型下一轮就读不到了）"
                      >
                        <XIcon className="h-3 w-3" />
                      </Button>
                    )}
                  </div>
                ))}
                <div className="text-[10px] text-muted-foreground/50">下一轮调用模型时读取；点 × 可在处理前删除</div>
              </div>
            )}
            {onActionConfirm && msg.role === "assistant" && (
              <ActionConfirmBar
                content={msg.content}
                isStreaming={isStreaming}
                isLast={isLast}
                onConfirm={onActionConfirm}
              />
            )}
            {showRunningPlaceholder && (
              <div className="flex items-center gap-2 mt-2 mb-1 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2">
                <span className="text-xs text-blue-700 dark:text-blue-400 inline-flex items-center gap-1.5">
                  <span className="inline-flex items-center gap-0.5" aria-hidden>
                    <span className="h-1.5 w-1.5 rounded-full bg-blue-500/70 animate-bounce" style={{ animationDelay: "0ms", animationDuration: "0.9s" }} />
                    <span className="h-1.5 w-1.5 rounded-full bg-blue-500/70 animate-bounce" style={{ animationDelay: "150ms", animationDuration: "0.9s" }} />
                    <span className="h-1.5 w-1.5 rounded-full bg-blue-500/70 animate-bounce" style={{ animationDelay: "300ms", animationDuration: "0.9s" }} />
                  </span>
                  <span>任务执行中，完成后这里会显示结果</span>
                </span>
                {onRefresh && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => void manualRefresh()}
                    className="ml-auto h-auto shrink-0 gap-1 rounded px-0 py-0 text-[10px] font-normal text-blue-600/70 hover:bg-transparent hover:text-blue-600 dark:text-blue-400/70 dark:hover:text-blue-400 transition-colors"
                    title="拉取最新进度"
                  >
                    <RefreshCwIcon className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} />
                    刷新
                  </Button>
                )}
              </div>
            )}
            {msg.role === "assistant" && !isStreaming && (
              <ChatStatusBanner
                status={msg.status || "completed"}
                error={msg.error}
                hasContent={Boolean(msg.content)}
                onResume={onResume ? () => onResume(msg) : undefined}
              />
            )}
            {msg.role === "assistant" && isStreaming && isLast && hasVisibleText(msg.content) && (
              // 已有正文仍在生成：统一用三点指示，放在时间/元信息行上方。
              <ThinkingIndicator showLabel={false} label="正在生成" className="mt-1" />
            )}
            {/* 回复卡片（图片缩略图等）统一放在消息末尾、时间/用量行之前 */}
            {msg.cards && msg.cards.length > 0 && (
              <CardRenderer cards={msg.cards} sessionId={sessionId} />
            )}
            <div className="flex items-center mt-2 gap-1.5 text-[10px] text-muted-foreground/40 tabular-nums flex-wrap">
              {/* 「补充信息」放在底部行最左侧；展开时编辑器占满整行 */}
              {isStreaming && isLast && onInject && (
                <div className={injectOpen ? "w-full basis-full min-w-0" : "flex min-w-0 items-center"}>
                  <InjectBox onInject={onInject} onOpenChange={setInjectOpen} />
                </div>
              )}
              <div className="ml-auto flex items-center gap-1.5 flex-wrap justify-end">
              {msg.model && (
                <span className="inline-flex items-center rounded-full bg-slate-500/8 text-slate-600/50 dark:text-slate-400/50 px-1.5 py-px font-normal proportional-nums">
                  {msg.model.split('/').pop() || msg.model}
                </span>
              )}
              {timeLabel && <span>{timeLabel}</span>}
              {timeLabel && (msg.usage || msg.ttfb_ms != null || msg.total_ms != null) && <span className="inline-block w-px h-2.5 bg-muted-foreground/15" />}
              {msg.usage && (
                <span title={`${msg.usage.input.toLocaleString()} in / ${msg.usage.output.toLocaleString()} out${msg.usage.cache > 0 ? ` / ${msg.usage.cache.toLocaleString()} cache` : ""}`} className="inline-flex items-center gap-0.5 rounded-full bg-blue-500/8 text-blue-600/50 dark:text-blue-400/50 px-1.5 py-px">
                  <span>↑{fmtTokens(msg.usage.input)}</span>
                  <span>↓{fmtTokens(msg.usage.output)}</span>
                  {msg.usage.cache > 0 && <span>⚡{fmtTokens(msg.usage.cache)}</span>}
                </span>
              )}
              {msg.ttfb_ms != null && (
                <span title={`首字耗时 ${msg.ttfb_ms}ms`} className="inline-flex items-center rounded-full bg-amber-500/8 text-amber-600/50 dark:text-amber-400/50 px-1.5 py-px">
                  TTFB {msg.ttfb_ms < 1000 ? `${msg.ttfb_ms}ms` : `${(msg.ttfb_ms / 1000).toFixed(1)}s`}
                </span>
              )}
              {msg.total_ms != null && (
                <span title={`总耗时 ${msg.total_ms}ms`} className="inline-flex items-center rounded-full bg-purple-500/8 text-purple-600/50 dark:text-purple-400/50 px-1.5 py-px">
                  总 {msg.total_ms < 1000 ? `${msg.total_ms}ms` : msg.total_ms < 60000 ? `${(msg.total_ms / 1000).toFixed(1)}s` : `${Math.floor(msg.total_ms / 60000)}m${Math.round((msg.total_ms % 60000) / 1000)}s`}
                </span>
              )}
              {msg.ttfb_ms != null && msg.total_ms != null && msg.total_ms > msg.ttfb_ms && (
                <span title={`实际生成耗时 ${msg.total_ms - msg.ttfb_ms}ms`} className="inline-flex items-center rounded-full bg-green-500/8 text-green-600/50 dark:text-green-400/50 px-1.5 py-px">
                  生成 {(msg.total_ms - msg.ttfb_ms) < 1000 ? `${msg.total_ms - msg.ttfb_ms}ms` : (msg.total_ms - msg.ttfb_ms) < 60000 ? `${((msg.total_ms - msg.ttfb_ms) / 1000).toFixed(1)}s` : `${Math.floor((msg.total_ms - msg.ttfb_ms) / 60000)}m${Math.round(((msg.total_ms - msg.ttfb_ms) % 60000) / 1000)}s`}
                </span>
              )}
              </div>
            </div>
          </>
        )}
        </div>
      </div>
    </div>
    <Lightbox
      images={userImages}
      index={userImageIndex}
      open={userLightboxOpen}
      onOpenChange={setUserLightboxOpen}
      onIndexChange={setUserImageIndex}
    />
    </TooltipProvider>
  );
}

// memo：会话切换时 setMessages 会触发整个列表重渲染，包裹后未变化的气泡跳过渲染。
export const MessageBubble = memo(MessageBubbleInner);
