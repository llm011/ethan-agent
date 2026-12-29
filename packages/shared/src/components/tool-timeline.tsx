
import { useConversationFindActive } from "../chat/conversation-find";
import { useState, useEffect, useRef, useMemo } from "react";
import {
  ChevronDown, ChevronRight, Terminal, Globe, FileText,
  Search, Clock, CheckCircle2, XCircle, Loader2, Code2, Sparkles,
  WrapText, Copy, Check, BrainCircuit, MessageSquareText, X, Ban, CircleHelp
} from "lucide-react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "../ui/tooltip";
import { Button } from "../ui/button";
import { registerPrismLanguages } from "./prism-languages";
import { ToolProgressNote } from "./tool-progress-note";

// 必须走共享的 PrismLight 实例：只要这里还 import 全量 `Prism`，
// 那 300 种语言就会顺着这个 import 重新进包，code-block 的瘦身就白做了。
const SyntaxHighlighter = registerPrismLanguages();
import { oneDark } from "react-syntax-highlighter/dist/esm/styles/prism";
import ReactMarkdown from "react-markdown";
import { markdownRemarkPlugins } from "@ethan/shared/lib/markdown";
import type { SearchResultCard } from "../chat/search-card-carousel";

export interface SubStep {
  tool: string;
  args: string;
  /** interrupted：仅前端展示态。只读场景残留的 running（流中断/其他设备在跑），
   *  由 ToolTimeline 内部映射，后端不会产出该值。 */
  state: "running" | "done" | "error" | "cancelled" | "interrupted";
  duration_ms?: number;
  result_preview?: string;
}

export interface ToolStep {
  tool: string;
  args: string;
  intent?: string;
  state: "running" | "done" | "error" | "cancelled" | "interrupted";
  duration_ms?: number;
  /** 模型生成这批 tool_calls 的流式耗时（ms）。start 事件即携带，running 态也可显示。 */
  gen_ms?: number;
  /** 工具执行完成时刻（epoch 秒）。done/error 后才有，前端显示「完成于 hh:mm」。 */
  ended_at?: number;
  /** 前端收到 start 事件时记下的本地时刻（epoch 秒）。只用于 running 态显示已用时，
   *  后端不落库：刷新后正在跑的工具拿不到它，就退回只显示转圈。 */
  started_at?: number;
  result_preview?: string;
  result_detail?: string;
  thought?: string;
  id?: string;
  sub_steps?: SubStep[];
  cards?: SearchResultCard[];
  entity_type?: string;
  entity_id?: string;
  skill_category?: string;
  injected?: string[];
  /** 运行中的实时输出（仅前端内存，后端不落库、不回放逐字内容）。
   *  只在工具 running 期间有意义；结束后由 result_detail 接手。 */
  liveOutput?: LiveOutputState;
}

/** 实时输出的前端状态。`text` 是已清洗的纯文本（后端已剥离 ANSI 并脱敏）。 */
export interface LiveOutputState {
  text: string;
  /** 因超出上限被省略的字符数；>0 表示这份输出不完整。 */
  droppedChars?: number;
}

interface ToolTimelineProps {
  steps: ToolStep[];
  defaultExpanded?: boolean;
  highlightIndex?: number;
  onHighlightDone?: () => void;
  /** Keep the sibling call diagram in sync with timeline visibility and navigation. */
  renderDiagram?: (showIntents: boolean, openStep: (index: number) => void) => React.ReactNode;
  /** 老会话回退：step 上没有 cards 时，用消息级 cards 兜底（避免历史数据丢失） */
  messageCards?: SearchResultCard[];
  /** 取消正在运行的工具调用（tool_call_id）。仅在工具 running 状态可用。 */
  onCancelTool?: (toolCallId: string) => void;
  sessionId?: string;
  // 后端消息行 id。流式期间占位消息还是 `tmp:xxx` 临时 id（不是数字），
  // 此时拿不到「原始参数/结果」接口要的数字 id，直接不渲染这两个入口。
  messageId?: number | string;
  fetchToolRaw?: (sessionId: string, messageId: number, index: number, field: "args" | "result" | "both", toolCallId?: string) => Promise<{ args?: string; result?: string }>;
}

const TOOL_ICONS: Record<string, React.ReactNode> = {
  shell:            <Terminal className="h-3 w-3" />,
  web_search:       <Search className="h-3 w-3" />,
  web_fetch:        <Globe className="h-3 w-3" />,
  file_read:        <FileText className="h-3 w-3" />,
  file_write:       <FileText className="h-3 w-3" />,
  file_list:        <FileText className="h-3 w-3" />,
  knowledge_search: <Search className="h-3 w-3" />,
  knowledge_add:    <FileText className="h-3 w-3" />,
  delegate_coding:  <Code2 className="h-3 w-3" />,
  memory_recall:    <BrainCircuit className="h-3 w-3" />,
};

function StateIcon({ state }: { state: ToolStep["state"] }) {
  if (state === "running") return <Loader2 className="h-3 w-3 animate-spin text-blue-400" />;
  if (state === "done")    return <CheckCircle2 className="h-3 w-3 text-green-400" />;
  if (state === "cancelled") return <Ban className="h-3 w-3 text-muted-foreground" />;
  // 中断/状态未知：可能是流中断，也可能正在其他设备运行，不能用「已取消」误导
  if (state === "interrupted") return <CircleHelp className="h-3 w-3 text-muted-foreground/70" />;
  return <XCircle className="h-3 w-3 text-red-400" />;
}

/** 取消按钮：点击后立即隐藏（乐观 UI），避免工具恰好完成时点 X 无反馈。
 *  cancelled=false 时工具已完成，SSE 会很快把 state 从 running 更新为 done/error/cancelled。 */
function CancelButton({ onClick }: { onClick: (e: React.MouseEvent) => void }) {
  const [clicked, setClicked] = useState(false);
  if (clicked) return <Loader2 className="ml-auto h-3 w-3 animate-spin text-muted-foreground/50 shrink-0" />;
  return (
    <Button
      variant="ghost"
      size="icon-xs"
      className="ml-auto size-auto h-5 w-5 rounded p-0.5 text-muted-foreground/50 hover:bg-red-500/10 hover:text-red-500 transition-colors shrink-0"
      title="终止此工具"
      onClick={(e) => { e.stopPropagation(); setClicked(true); onClick(e); }}
    >
      <X className="h-3 w-3" />
    </Button>
  );
}

function formatDuration(ms?: number) {
  if (ms === undefined) return "";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

/** 运行中已用时：超过一分钟用「1m 05s」，免得长工具显示成 612.4s。 */
function formatElapsed(ms: number) {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const mins = Math.floor(ms / 60_000);
  const secs = Math.round((ms % 60_000) / 1000);
  return secs === 60 ? `${mins + 1}m 00s` : `${mins}m ${String(secs).padStart(2, "0")}s`;
}

/** 工具完成时刻：当天只显示 hh:mm，跨天带月日，省地方又不会误导。
 *  ended_at 是 epoch 秒（后端下发）。历史消息没有该字段时返回 null，前端就不显示。 */
function formatEndedAt(epochSec?: number): { label: string; full: string } | null {
  if (epochSec == null || !Number.isFinite(epochSec) || epochSec <= 0) return null;
  const d = new Date(epochSec * 1000);
  if (Number.isNaN(d.getTime())) return null;
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth()
    && d.getDate() === now.getDate();
  const label = sameDay ? hm : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
  const full = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}:${pad(d.getSeconds())}`;
  return { label, full };
}

function tryFormatJson(text: string): { formatted: string; language: string } {
  try {
    const trimmed = text.trim();
    if ((trimmed.startsWith("{") || trimmed.startsWith("[")) && (trimmed.endsWith("}") || trimmed.endsWith("]"))) {
      return { formatted: JSON.stringify(JSON.parse(trimmed), null, 2), language: "json" };
    }
  } catch {}
  if (text.startsWith("<") && (text.includes("</") || text.includes("/>"))) {
    return { formatted: text, language: "xml" };
  }
  if (text.includes("Traceback") || text.includes("Error:") || text.includes("Exception")) {
    return { formatted: text, language: "python" };
  }
  return { formatted: text, language: "text" };
}

const HL_STYLE = { margin: 0, borderRadius: "0.5rem", fontSize: "0.75rem", lineHeight: "1.5" };

/** 解析 [image:<mime>:<base64>:<filename>] 标记。返回 null 表示不是图片标记。 */
function parseImageMarker(detail: string): { mime: string; b64: string; filename: string } | { tooLarge: true; mime: string; size: string; filename: string } | null {
  if (!detail.startsWith("[image:")) return null;
  // [image:<mime>:<b64>:<filename>]
  // base64 不含冒号，filename 不含 ]，所以 split(":", 3) 安全
  const m = detail.match(/^\[image:([^:]+):([^:]+):([^\]]+)\]$/);
  if (!m) return null;
  const [, mime, payload, filename] = m;
  if (mime === "too-large") {
    // 格式实际上是 [image:too-large:<mime>:<size>:<filename>]
    // 上面正则把 mime 匹配成 "too-large"，payload 是真实 mime，filename 是 "size:filename"
    const parts = filename.split(":");
    return { tooLarge: true, mime: payload, size: parts[0] || "?", filename: parts.slice(1).join(":") || "image" };
  }
  return { mime, b64: payload, filename };
}

function ImageOutput({ detail }: { detail: string }) {
  const [copied, setCopied] = useState(false);
  const parsed = useMemo(() => parseImageMarker(detail), [detail]);
  if (!parsed) return null;

  if ("tooLarge" in parsed) {
    return (
      <div className="px-3 py-3 text-center text-xs text-muted-foreground">
        🖼️ {parsed.filename}（{parsed.mime}，{parsed.size} 字节，过大未渲染）
      </div>
    );
  }

  const src = `data:${parsed.mime};base64,${parsed.b64}`;
  const handleCopy = async () => {
    await navigator.clipboard.writeText(detail);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="relative">
      <div className="flex items-center justify-between mb-0.5 px-0.5">
        <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
          🖼️ {parsed.filename} · {parsed.mime}
        </span>
        <Button
          variant="ghost"
          size="icon-xs"
          onClick={handleCopy}
          title="复制 Base64"
          className="size-auto h-5 w-5 rounded p-1 text-muted-foreground hover:bg-muted transition-colors"
        >
          {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
        </Button>
      </div>
      <div className="max-h-96 overflow-y-auto rounded flex justify-center bg-muted/20 p-2">
        <img
          src={src}
          alt={parsed.filename}
          className="max-w-full max-h-96 object-contain rounded"
          style={{ imageRendering: "auto" }}
        />
      </div>
    </div>
  );
}

function DetailOutput({ detail, onFetchFull }: { detail: string; onFetchFull?: () => Promise<string | undefined> }) {
  const [wrap, setWrap] = useState(false);
  const [copied, setCopied] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const isImage = detail.startsWith("[image:");
  const { formatted, language } = useMemo(() => tryFormatJson(detail), [detail]);

  const customStyle = useMemo(() => ({ ...HL_STYLE, overflowX: wrap ? "hidden" as const : "auto" as const }), [wrap]);

  useEffect(() => {
    const pre = containerRef.current?.querySelector("pre");
    if (pre) {
      pre.style.whiteSpace = wrap ? "pre-wrap" : "pre";
      pre.style.wordBreak = wrap ? "break-all" : "normal";
      pre.style.overflowX = wrap ? "hidden" : "auto";
    }
  }, [wrap]);

  const handleCopy = async () => {
    try {
      let content = detail;
      if (onFetchFull) {
        const full = await onFetchFull();
        if (full) content = full;
      }
      await navigator.clipboard.writeText(content);
    } catch {
      await navigator.clipboard.writeText(detail);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  if (isImage) {
    return <ImageOutput detail={detail} />;
  }

  return (
    <div ref={containerRef} className="relative">
      <div className="flex items-center justify-between mb-0.5 px-0.5">
        <span className="text-[10px] uppercase tracking-wide text-muted-foreground">输出</span>
        <div className="flex items-center gap-0.5">
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={() => setWrap(w => !w)}
            title={wrap ? "关闭自动换行" : "开启自动换行"}
            className={`size-auto h-5 w-5 rounded p-1 hover:bg-muted transition-colors ${wrap ? "text-foreground" : "text-muted-foreground"}`}
          >
            <WrapText className="h-3 w-3" />
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={handleCopy}
            title="复制"
            className="size-auto h-5 w-5 rounded p-1 text-muted-foreground hover:bg-muted transition-colors"
          >
            {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
          </Button>
        </div>
      </div>
      <div className="max-h-80 overflow-y-auto rounded">
        <SyntaxHighlighter
          language={language}
          style={oneDark}
          customStyle={customStyle}
          showLineNumbers
          lineNumberStyle={{ color: "#555", fontSize: "0.65rem", minWidth: "2em" }}
        >
          {formatted}
        </SyntaxHighlighter>
      </div>
    </div>
  );
}

function parseSearchResults(detail: string): SearchResultCard[] | null {
  const blocks = detail.split(/\n\n+/);
  const results: SearchResultCard[] = [];
  for (const block of blocks) {
    let lines = block.split("\n").map(l => l.trimEnd()).filter(l => l.trim());
    if (lines.length === 0) continue;
    if (/^Found ~\d+ results/i.test(lines[0])) {
      lines = lines.slice(1);
      if (lines.length === 0) continue;
    }
    const urlLine = lines.find(l => /^https?:\/\//.test(l.trim()));
    if (!urlLine) continue;
    const url = urlLine.trim();
    const titleLine = lines.find(l => /^\*\*.*\*\*$/.test(l.trim())) ?? lines[0];
    const m = titleLine.match(/^\*\*(?:\[([^\]]*)\]\s*)?(.+?)(?:\s{2}\[(\d{4}[^\]]*)\])?\*\*$/);
    let title = titleLine.replace(/^\*\*|\*\*$/g, "");
    let source = "";
    let published = "";
    if (m) {
      source = m[1] || "";
      title = m[2] || title;
      published = m[3] || "";
    }
    const snippetLines = lines.filter(l => l !== titleLine && l !== urlLine);
    const snippet = snippetLines.join(" ").trim();
    results.push({ type: "search_result", title, url, snippet, engine: source || "", source: "", published: published || "" });
  }
  return results.length > 0 ? results : null;
}

/** web_search 详情：优先消费后端产出的结构化搜索卡片，也兼容旧文本格式解析（浅色可读列表） */

/** 将 ISO / 日期字符串统一格式化为 YYYY-MM-DD；无法解析则原样返回前 10 字符 */
function formatDate(raw: string): string {
  if (!raw) return "";
  // 已是 YYYY-MM-DD 格式（10 字符）
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
  // 尝试解析 ISO（2026-08-03T07:06:33.218901+00:00 / 2026-08-03T07:06:33Z）
  const d = new Date(raw);
  if (!isNaN(d.getTime())) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }
  // 兜底：截取前 10 字符
  return raw.slice(0, 10);
}

function SearchResultList({ results }: { results: SearchResultCard[] }) {
  return (
    <div className="flex gap-3 overflow-x-auto pb-1 rounded-md" data-scrollbar-autohide>
      {results.map((r, i) => {
        let domain = "";
        try { domain = new URL(r.url).hostname.replace(/^www\./, ""); } catch {}
        return (
          <a
            key={`${r.url}-${i}`}
            href={r.url}
            target="_blank"
            rel="noopener noreferrer"
            style={{ textDecoration: "none" }}
            className="block w-[250px] min-w-[250px] max-w-[250px] flex-shrink-0 px-3 py-2 rounded-lg border border-border/60 bg-background no-underline hover:bg-muted/50 hover:border-border transition-colors group"
          >
            <div className="flex items-center gap-1.5 mb-1 min-w-0">
              {r.engine && (
                <span className="text-[10px] px-1.5 py-0 rounded-full font-medium bg-primary/10 text-primary shrink-0 uppercase tracking-wide">
                  {r.engine}
                </span>
              )}
              {r.source && (
                <span className="text-[10px] text-muted-foreground/60 truncate min-w-0 flex-1">{r.source}</span>
              )}
              {r.published && (
                <span className="text-[10px] text-muted-foreground/60 shrink-0 tabular-nums">{formatDate(r.published)}</span>
              )}
            </div>
            <div className="text-sm font-medium text-foreground/85 group-hover:text-primary line-clamp-2 leading-snug">
              {r.title}
            </div>
            {r.snippet && (
              <p className="text-xs text-muted-foreground/70 mt-1 line-clamp-3 leading-relaxed">
                {r.snippet}
              </p>
            )}
            <div className="text-[10px] text-muted-foreground/50 mt-1 truncate">{domain}</div>
          </a>
        );
      })}
    </div>
  );
}

/** 工具参数：截断显示 + hover 弹出完整内容 + 复制按钮
 *  使用 Tooltip(Portal+Positioner) 弹出：超出容器/视口时自动翻转方向，不会被祖先 overflow 裁剪 */
function ArgsPopover({ text, maxW = "max-w-[800px]", onFetchFull }: { text: string; maxW?: string; onFetchFull?: () => Promise<string | undefined> }) {
  const [copied, setCopied] = useState(false);
  const finding = useConversationFindActive();

  const handleCopy = async (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    setCopied(true);
    try {
      let content = text;
      if (onFetchFull) {
        const full = await onFetchFull();
        if (full) content = full;
      }
      await navigator.clipboard.writeText(content);
    } catch {
      await navigator.clipboard.writeText(text);
    }
    setTimeout(() => setCopied(false), 1500);
  };

  const trigger = (
    <span className="inline-flex items-center max-w-full group/args cursor-default">
      <span className={`text-sm text-muted-foreground ${finding ? "whitespace-pre-wrap break-all" : "truncate"} min-w-0 ${maxW}`}>
        ({text})
      </span>
      <Button
        variant="ghost"
        size="icon-xs"
        onClick={handleCopy}
        className="ml-1 size-auto h-4 w-4 shrink-0 rounded p-0 text-muted-foreground/60 hover:bg-transparent hover:text-foreground transition-colors"
        title="复制参数"
      >
        {copied ? <Check className="h-3 w-3 text-green-500" /> : <Copy className="h-3 w-3" />}
      </Button>
    </span>
  );

  if (text.length <= 60) return trigger;

  return (
    <Tooltip>
      <TooltipTrigger render={trigger} />
      <TooltipContent
        side="bottom"
        align="start"
        sideOffset={4}
        className="max-w-[min(80vw,500px)]! max-h-[200px] overflow-auto bg-popover text-popover-foreground shadow-md font-mono text-xs whitespace-pre-wrap break-words px-3 py-2 rounded-md border"
      >
        {text}
      </TooltipContent>
    </Tooltip>
  );
}

/** 运行中工具的实时输出：默认紧凑（最近几行），可展开。
 *
 *  只做纯文本渲染（不解析 HTML/Markdown），内容在后端已清洗。
 *  没有输出时如实显示「等待输出」——不显示假的进度条或百分比。 */
const LIVE_TAIL_LINES = 6;
const LIVE_EXPANDED_MAX_LINES = 400;

function LiveOutputPane({ live, state }: { live: LiveOutputState; state: ToolStep["state"] }) {
  const [expanded, setExpanded] = useState(false);
  const running = state === "running";
  const text = live.text;
  const lines = useMemo(() => (text ? text.replace(/\n$/, "").split("\n") : []), [text]);
  const bodyRef = useRef<HTMLDivElement>(null);
  // 运行中且用户没有向上滚动时，自动跟随到最新一行。
  const stickToBottom = useRef(true);
  useEffect(() => {
    const el = bodyRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [text, expanded]);
  const onScroll = () => {
    const el = bodyRef.current;
    if (el) stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };
  const toggle = () => { stickToBottom.current = true; setExpanded(v => !v); };

  if (!text) {
    return (
      <div className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground/60" data-live-output="empty">
        <span className="h-1.5 w-1.5 rounded-full bg-muted-foreground/40 animate-pulse" />
        {running ? "等待输出…" : "无输出"}
      </div>
    );
  }
  const shown = expanded ? lines.slice(-LIVE_EXPANDED_MAX_LINES) : lines.slice(-LIVE_TAIL_LINES);
  const hiddenAbove = lines.length - shown.length;
  return (
    <div className="mt-1 rounded-md border border-border/60 bg-muted/20 overflow-hidden" data-live-output={expanded ? "expanded" : "compact"}>
      <div className="flex items-center gap-2 px-2 py-1 text-[10px] text-muted-foreground/70">
        <span className="uppercase tracking-wide">实时输出</span>
        {live.droppedChars ? (
          <span title="输出超过保留上限，前面的内容已省略">已省略 {live.droppedChars.toLocaleString()} 字符</span>
        ) : null}
        <Button
          variant="ghost"
          size="sm"
          aria-label={expanded ? "收起实时输出" : "展开实时输出"}
          aria-expanded={expanded}
          onClick={(e) => { e.stopPropagation(); toggle(); }}
          className="ml-auto h-auto gap-0.5 rounded px-1 py-0.5 text-[10px] font-normal hover:bg-muted/60 hover:text-foreground transition-colors"
        >
          {expanded ? <ChevronDown className="h-2.5 w-2.5" /> : <ChevronRight className="h-2.5 w-2.5" />}
          {expanded ? "收起" : `展开全部（${lines.length} 行）`}
        </Button>
      </div>
      <div
        ref={bodyRef}
        onScroll={onScroll}
        className={`px-2 pb-1.5 font-mono text-[11px] leading-relaxed text-foreground/80 whitespace-pre-wrap break-all ${expanded ? "max-h-80 overflow-y-auto" : ""}`}
      >
        {hiddenAbove > 0 && !expanded ? <div className="text-muted-foreground/40">… 前 {hiddenAbove} 行已收起 …</div> : null}
        {shown.map((line, i) => <div key={i}>{line || "\u00a0"}</div>)}
      </div>
    </div>
  );
}

function StepRow({ step, isLast, highlight, fallbackCards, onCancelTool, sessionId, messageId, stepIndex, fetchToolRaw, now }: { step: ToolStep; isLast: boolean; highlight: boolean; fallbackCards?: SearchResultCard[]; onCancelTool?: (toolCallId: string) => void; sessionId?: string; messageId?: number | string; stepIndex: number; fetchToolRaw?: (sessionId: string, messageId: number, index: number, field: "args" | "result" | "both", toolCallId?: string) => Promise<{ args?: string; result?: string }>; now: number }) {
  const finding = useConversationFindActive();
  const hasSubs = step.sub_steps && step.sub_steps.length > 0;
  const [subOpen, setSubOpen] = useState(false);
  const isDelegate = step.tool === "delegate_coding";
  const subDoneCount = hasSubs ? step.sub_steps!.filter(s => s.state !== "running").length : 0;

  // 只有落库后的数字 id 才能查；占位消息的 tmp id 会被后端当非法路径参数拒掉。
  const numericMessageId = typeof messageId === "number" ? messageId : undefined;

  const fetchArgs = useMemo(() => {
    if (!fetchToolRaw || !sessionId || numericMessageId == null) return undefined;
    return async () => {
      const data = await fetchToolRaw(sessionId, numericMessageId, stepIndex, "args", step.id);
      return data.args;
    };
  }, [fetchToolRaw, sessionId, numericMessageId, stepIndex, step.id]);

  const fetchResult = useMemo(() => {
    if (!fetchToolRaw || !sessionId || numericMessageId == null) return undefined;
    return async () => {
      const data = await fetchToolRaw(sessionId, numericMessageId, stepIndex, "result", step.id);
      return data.result;
    };
  }, [fetchToolRaw, sessionId, numericMessageId, stepIndex, step.id]);

  const hasDetail = (step.thought || step.result_detail) && step.state !== "running";
  const endedAt = formatEndedAt(step.ended_at);
  const [detailOpenState, setDetailOpen] = useState(false);
  const detailOpen = finding || detailOpenState;
  const rowRef = useRef<HTMLDivElement>(null);
  // web_search 详情优先用 step 自带的结构化卡片；老会话仅在 fallbackCards 门控放行时回退到消息级 cards；再兼容旧文本格式解析（不丢数据）
  const searchResults: SearchResultCard[] | null = step.tool === "web_search"
    ? ((step.cards && step.cards.length > 0) ? step.cards
        : (fallbackCards && fallbackCards.length > 0 ? fallbackCards
          : (step.result_detail ? parseSearchResults(step.result_detail) : null)))
    : null;

  useEffect(() => {
    if (!highlight) return;
    setDetailOpen(true);
    const timer = setTimeout(() => {
      rowRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 100);
    return () => clearTimeout(timer);
  }, [highlight]);

  return (
    <div ref={rowRef} className={`flex gap-2 pt-2 ${highlight ? "rounded-md bg-primary/5 -mx-1 px-1" : ""}`}>
      <div className="flex flex-col items-center mt-0.5">
        <StateIcon state={step.state} />
        {!isLast && (
          <div className="w-px flex-1 bg-border/50 mt-1 min-h-[14px]" />
        )}
      </div>

      <div className="flex-1 min-w-0 pb-1">
        {step.injected && step.injected.length > 0 && (
          <div className="mb-1.5 rounded-md bg-blue-500/8 border border-blue-500/20 px-2.5 py-1.5">
            <div className="flex items-start gap-1.5">
              <MessageSquareText className="h-3 w-3 text-blue-500 shrink-0 mt-0.5" />
              <div className="flex-1 min-w-0">
                <div className="text-[10px] text-blue-600 dark:text-blue-400 font-medium mb-0.5">补充信息</div>
                {step.injected.map((msg, i) => (
                  <p key={i} className="text-xs text-foreground/70 leading-relaxed whitespace-pre-wrap break-words">
                    {msg}
                  </p>
                ))}
              </div>
            </div>
          </div>
        )}
        <div
          className={"flex items-center gap-1.5 flex-wrap" + (hasDetail ? " cursor-pointer" : "")}
          onClick={() => hasDetail && setDetailOpen(o => !o)}
        >
          <span className="text-muted-foreground/60">
            {TOOL_ICONS[step.tool] ?? <Terminal className="h-3 w-3" />}
          </span>
          <span className="text-sm font-mono font-medium text-foreground/85">
            {step.tool}
          </span>
          {step.skill_category && (
            <span className={`text-[10px] px-1.5 py-0 rounded-full font-medium shrink-0 ${
              step.skill_category === "default" ? "bg-green-500/15 text-green-600"
              : step.skill_category === "discoverable" ? "bg-amber-500/15 text-amber-600"
              : "bg-gray-400/15 text-gray-500"
            }`}>
              {step.skill_category === "default" ? "常驻" : step.skill_category === "discoverable" ? "按需" : "插件"}
            </span>
          )}
          {step.args && (
            <ArgsPopover text={step.args} onFetchFull={fetchArgs} />
          )}
          {hasSubs && (
            <Button
              variant="ghost"
              size="sm"
              className="h-auto gap-0.5 rounded px-1 py-0.5 text-xs font-normal text-muted-foreground/70 hover:bg-muted/60 hover:text-foreground transition-colors"
              onClick={(e) => { e.stopPropagation(); setSubOpen(o => !o); }}
            >
              {subOpen
                ? <ChevronDown className="h-2.5 w-2.5" />
                : <ChevronRight className="h-2.5 w-2.5" />}
              {subDoneCount}/{step.sub_steps!.length} 步
            </Button>
          )}
          {hasDetail && (
            <Button
              variant="ghost"
              size="sm"
              className="h-auto gap-0.5 rounded px-1 py-0.5 text-xs font-normal text-muted-foreground/70 hover:bg-muted/60 hover:text-foreground transition-colors"
              onClick={(e) => { e.stopPropagation(); setDetailOpen(o => !o); }}
            >
              {detailOpen
                ? <ChevronDown className="h-2.5 w-2.5" />
                : <ChevronRight className="h-2.5 w-2.5" />}
              详情
            </Button>
          )}
          {(step.gen_ms != null || (step.state === "running" && step.started_at != null) || (step.duration_ms != null && step.state !== "running") || (endedAt && step.state !== "running")) && (
            <span className="ml-auto text-xs text-muted-foreground/60 flex items-center gap-2 shrink-0">
              {/* ⏱ 运行中已用时：start 事件到达时记下本地时刻，done 后由 duration_ms 接手 */}
              {step.state === "running" && step.started_at != null && (
                <span className="flex items-center gap-0.5 tabular-nums">
                  <Clock className="h-2.5 w-2.5" />
                  {formatElapsed(Math.max(0, Math.round((now - step.started_at) * 1000)))}
                </span>
              )}
              {/* ✨ 模型生成耗时：start 事件即下发，running 态也显示 */}
              {step.gen_ms != null && (
                <Tooltip>
                  <TooltipTrigger
                    render={<span className="flex items-center gap-0.5">
                      <Sparkles className="h-2.5 w-2.5" />
                      {formatDuration(step.gen_ms)}
                    </span>}
                  />
                  <TooltipContent side="top">模型生成耗时</TooltipContent>
                </Tooltip>
              )}
              {/* 🕐 工具执行耗时：与原行为一致，done 后才显示 */}
              {step.duration_ms != null && step.state !== "running" && (
                <Tooltip>
                  <TooltipTrigger
                    render={<span className="flex items-center gap-0.5">
                      <Clock className="h-2.5 w-2.5" />
                      {formatDuration(step.duration_ms)}
                    </span>}
                  />
                  <TooltipContent side="top">工具执行耗时</TooltipContent>
                </Tooltip>
              )}
              {/* ✅ 完成时刻：跟在耗时后，同字号同色系不抢视线；当天只到分钟，跨天带日期 */}
              {endedAt && step.state !== "running" && (
                <Tooltip>
                  <TooltipTrigger
                    render={<span className="flex items-center gap-0.5 tabular-nums">
                      <Check className="h-2.5 w-2.5" />
                      {endedAt.label}
                    </span>}
                  />
                  <TooltipContent side="top">执行完成于 {endedAt.full}</TooltipContent>
                </Tooltip>
              )}
            </span>
          )}
          {step.state === "running" && onCancelTool && step.id && (
            <CancelButton onClick={(e) => { e.stopPropagation(); onCancelTool(step.id!); }} />
          )}
        </div>

        {step.intent?.trim() && (
          <div className="mt-1"><ToolProgressNote text={step.intent.trim()} /></div>
        )}

        {step.liveOutput && step.state === "running" && (
          <LiveOutputPane live={step.liveOutput} state={step.state} />
        )}

        {hasSubs && (subOpen || finding) && (
          <div className="mt-1.5 ml-1 pl-3 border-l border-border/40 space-y-0.5">
            {step.sub_steps!.map((sub, j) => (
              <div key={j} className="flex items-start gap-1.5 py-0.5">
                <span className="mt-0.5 shrink-0">
                  <StateIcon state={sub.state} />
                </span>
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-xs font-mono text-muted-foreground/80">
                      {sub.tool}
                    </span>
                    {sub.args && (
                      <ArgsPopover text={sub.args} maxW="max-w-[550px]" />
                    )}
                    {sub.duration_ms != null && sub.state !== "running" && (
                      <span className="ml-auto text-xs text-muted-foreground/50 shrink-0">
                        {formatDuration(sub.duration_ms)}
                      </span>
                    )}
                  </div>
                  {sub.result_preview && sub.state !== "running" && (
                    <p className="text-xs text-muted-foreground/50 mt-0.5 truncate leading-relaxed">
                      {sub.result_preview}
                    </p>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {isDelegate && step.result_preview && step.state !== "running" && !detailOpen && (
          <div className="mt-1.5 flex items-start gap-1.5 rounded-md bg-amber-500/10 border border-amber-500/25 px-2 py-1">
            <Sparkles className="h-3 w-3 text-amber-500 shrink-0 mt-0.5" />
            <p className="text-[10px] text-amber-700 dark:text-amber-300 leading-relaxed line-clamp-3">
              {step.result_preview}
            </p>
          </div>
        )}

        {!isDelegate && step.result_preview && step.state !== "running" && !detailOpen && (
          <p className="text-xs text-muted-foreground/60 mt-0.5 leading-relaxed line-clamp-2 font-mono whitespace-pre-wrap break-all">
            {step.result_preview}
          </p>
        )}

        {detailOpen && (
          <div className="mt-1.5 rounded-md border border-border bg-background overflow-hidden">
            {step.thought && (
              <div className="px-3 py-2 border-b border-border/50">
                <div className="text-[10px] uppercase tracking-wide text-muted-foreground mb-1">思考</div>
                <div className="text-sm text-foreground/80 leading-relaxed prose prose-sm prose-neutral dark:prose-invert max-w-none">
                  <ReactMarkdown remarkPlugins={markdownRemarkPlugins()}>{step.thought}</ReactMarkdown>
                </div>
              </div>
            )}
            {step.result_detail && (
              <div className="px-3 py-2">
                {searchResults ? <SearchResultList results={searchResults} /> : <DetailOutput detail={step.result_detail} onFetchFull={fetchResult} />}
              </div>
            )}
            <div className="flex justify-center pb-1">
              <Button
                variant="ghost"
                size="sm"
                aria-label="收起操作详情"
                onClick={() => setDetailOpen(false)}
                className="h-auto rounded px-2 py-0.5 text-[11px] leading-4 font-normal text-muted-foreground/60 hover:bg-transparent hover:text-muted-foreground transition-colors"
              >
                收起 ↑
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** Only use the successful public report, never its input or an error/result detail. */
function NoteRow({ step }: { step: ToolStep }) {
  const text = step.state === "done" ? step.result_preview?.trim() : undefined;
  const status = {
    running: "汇报进展…", done: "已汇报进展", error: "进展汇报失败",
    cancelled: "进展汇报已取消", interrupted: "进展汇报状态未知",
  }[step.state];
  return (
    <div className="flex gap-2 pt-2">
      <div className="mt-0.5 shrink-0">
        <StateIcon state={step.state} />
      </div>
      <div className="min-w-0 flex-1 pb-1">
        <ToolProgressNote text={text || status} isResultPreview={!!text} />
      </div>
    </div>
  );
}

export function ToolTimeline({ steps: rawSteps, defaultExpanded = false, highlightIndex, renderDiagram, messageCards, onCancelTool, sessionId, messageId, fetchToolRaw }: ToolTimelineProps) {
  const steps = useMemo(() => {
    if (onCancelTool || !rawSteps.some(s => s.state === "running")) return rawSteps;
    // 只读场景（无 onCancelTool，如分享/历史回放）残留的 running：真实取消会由后端
    // 落库为 cancelled；这里残留的 running 多为流中断或「会话正在其他设备运行」，
    // 标成 cancelled 会误导，显示为 interrupted（状态未知）更诚实。
    return rawSteps.map(s => s.state === "running" ? { ...s, state: "interrupted" as const } : s);
  }, [rawSteps, onCancelTool]);
  const hasHighlight = highlightIndex !== undefined;
  const finding = useConversationFindActive();
  const [expandedState, setExpanded] = useState(defaultExpanded || hasHighlight);
  const [diagramStep, setDiagramStep] = useState<number>();
  const expanded = finding || expandedState;
  const closeTimeline = () => {
    setExpanded(false);
    setDiagramStep(undefined);
  };
  const openDiagramStep = (index: number) => {
    setDiagramStep(index);
    setExpanded(true);
  };
  // 进展汇报不是「动作」，不计入步数。
  const actionSteps = steps.filter(s => s.tool !== "progress_note");
  const hasRunning = actionSteps.some(s => s.state === "running");
  const doneCount = actionSteps.filter(s => s.state !== "running").length;
  // 运行中的步骤要显示已用时：每秒推进一次，全部结束后停掉定时器。
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!hasRunning) return;
    const id = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, [hasRunning]);
  const summaryNames = [...new Set(steps.map(s => s.tool))].join(", ");
  // messageCards 是整条消息合并后的搜索结果，无法按 step 拆分归属。
  // 仅当消息里恰好只有一个 web_search step 时才用它兜底（归属唯一）；
  // 多个搜索时传 undefined，各 step 回退到自身 result_detail 文本解析，避免重复与错配。
  const webSearchCount = steps.filter(s => s.tool === "web_search").length;
  const fallbackCards = webSearchCount === 1 ? messageCards : undefined;

  useEffect(() => {
    if (hasHighlight) {
      setExpanded(true);
    } else if (!defaultExpanded) {
      setExpanded(false);
      setDiagramStep(undefined);
    }
  }, [hasHighlight, defaultExpanded]);

  return (
    <TooltipProvider delay={150}>
    <div className="mb-3 rounded-lg border border-border/50 bg-muted/30 overflow-hidden">
      <Button
        variant="ghost"
        className="w-full h-auto items-center justify-start gap-2 rounded-none px-3 py-2 text-xs font-normal text-muted-foreground
                   hover:bg-muted/50 hover:text-foreground transition-colors text-left"
        type="button"
        aria-expanded={expanded}
        onClick={() => expandedState ? closeTimeline() : setExpanded(true)}
      >
        {expanded
          ? <ChevronDown className="h-3 w-3 shrink-0" />
          : <ChevronRight className="h-3 w-3 shrink-0" />}
        <span className="font-medium shrink-0 whitespace-nowrap">
          {hasRunning ? `Running · ${doneCount}/${actionSteps.length} done` : `${doneCount} action${doneCount !== 1 ? "s" : ""}`}
        </span>
        <span className="truncate opacity-60">{summaryNames}</span>
        {hasRunning && <Loader2 className="h-3 w-3 animate-spin ml-auto shrink-0 text-blue-400" />}
      </Button>

      {expanded && (
        <div className="px-3 pb-1 space-y-0">
          {steps.map((step, i) => (
            step.tool === "progress_note"
              ? <NoteRow key={i} step={step} />
              : <StepRow key={i} step={step} isLast={i === steps.length - 1} highlight={i === (diagramStep ?? highlightIndex)} fallbackCards={fallbackCards} onCancelTool={onCancelTool} sessionId={sessionId} messageId={messageId} stepIndex={i} fetchToolRaw={fetchToolRaw} now={now} />
          ))}
          {/* 收起入口弱化：不占整行、无背景，悬停才略微加深 */}
          <div className="flex justify-center">
            <Button
              variant="ghost"
              size="sm"
              aria-label="收起操作列表"
              onClick={closeTimeline}
              className="mt-0.5 h-auto rounded px-2 py-0.5 text-[11px] leading-4 font-normal text-muted-foreground/60 hover:bg-transparent hover:text-muted-foreground transition-colors"
            >
              收起 ↑
            </Button>
          </div>
        </div>
      )}
    </div>
    {renderDiagram?.(!expanded, openDiagramStep)}
    </TooltipProvider>
  );
}
