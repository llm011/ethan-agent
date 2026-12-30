import { useEffect, useMemo, useRef, useState } from "react";
import { toPng } from "html-to-image";
import { ShareMarkdownEditor } from "@ethan/shared/components/share-markdown-editor";
import "@ethan/shared/components/share-markdown-editor.css";
import { copyPngToBrowserClipboard } from "@ethan/shared/lib/image-clipboard";
import { Checkbox } from "@ethan/shared/ui/checkbox";
import { Button } from "@ethan/shared/ui/button";
import { isTauri, invoke } from "@tauri-apps/api/core";
import { Share2, Check, Copy, Loader2, X, FolderOpen, AlertCircle, Pencil, Eye } from "lucide-react";
import { MarkdownContent } from "./markdown";
import { A2uiCard } from "./a2ui-card";
import { fmtTokens, formatEpochDateTime } from "@/lib/utils";
import type { Message } from "@ethan/shared/chat/types";

function formatTime(ts?: number | string | null): string {
  return formatEpochDateTime(ts);
}

// 毫秒 → 紧凑时长，与气泡底部统计行一致
function fmtDur(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.floor(ms / 60000)}m${Math.round((ms % 60000) / 1000)}s`;
}

function snippet(text: string, n = 80): string {
  const cleaned = text
    .replace(/```[\s\S]*?```/g, " [代码] ")
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^\s{0,3}#{1,6}\s+/gm, "")
    .replace(/^\s{0,3}>\s?/gm, "")
    .replace(/\*\*([^\n*]+?)\*\*/g, "$1")
    .replace(/~~([^\n~]+?)~~/g, "$1")
    .replace(/(^|[^\p{L}\p{N}_])__([^\n_]+?)__(?=[^\p{L}\p{N}_]|$)/gu, "$1$2")
    .replace(/(^|[^\p{L}\p{N}_])_([^\n_]+?)_(?=[^\p{L}\p{N}_]|$)/gu, "$1$2")
    .replace(/(?<!\*)\*(\S[^\n*]*?\S|\S)\*(?!\*)/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
  return cleaned.length > n ? cleaned.slice(0, n) + "…" : cleaned;
}

function keyOf(m: Message, i: number): string {
  return m.id != null ? `id:${m.id}` : `idx:${i}`;
}

// 默认自适应；宽度档位受预览可用宽度约束，不横向裁切。
const SHARE_WIDTHS = [
  { label: "自适应", value: 0, desc: "随预览区域宽度自动换行" },
  { label: "紧凑", value: 560, desc: "560px · 纯文字、短回答" },
  { label: "标准", value: 720, desc: "720px · 常规对话" },
  { label: "宽", value: 960, desc: "960px · 代码块、中等表格" },
  { label: "超宽", value: 1200, desc: "1200px · 宽表格、复杂代码" },
] as const;

interface ShareModeProps {
  open: boolean;
  messages: Message[];
  defaultSelectedKey: string | null;
  onClose: () => void;
}

export function ShareMode({ open, messages, defaultSelectedKey, onClose }: ShareModeProps) {
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(defaultSelectedKey ? [defaultSelectedKey] : []),
  );
  const [includeMeta, setIncludeMeta] = useState(true);
  const [includeStats, setIncludeStats] = useState(true);
  const [includeCards, setIncludeCards] = useState(true);
  const [cardsOnly, setCardsOnly] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [resultImage, setResultImage] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  // 保存结果：path 为 null 表示仅完成浏览器下载（无法定位文件夹）
  const [saveInfo, setSaveInfo] = useState<{ path: string | null; filename: string } | null>(null);
  const [editedContent, setEditedContent] = useState<Record<string, string>>({});
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [cardWidth, setCardWidth] = useState<number>(0);
  const [mobileSelectorOpen, setMobileSelectorOpen] = useState(false);
  const previewRef = useRef<HTMLDivElement>(null);
  const imageRevision = useRef(0);

  // Esc 关闭
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const selectedMessages = useMemo(
    () => messages.map((m, i) => ({ ...m, shareKey: keyOf(m, i) })).filter((m) => selected.has(m.shareKey)),
    [messages, selected],
  );
  // 选中消息中是否有 A2UI 卡片
  const hasCards = selectedMessages.some((m) => m.a2ui && m.a2ui.length > 0);

  // 当没有选中任何带卡片的消息时，重置 cardsOnly 避免导出空白
  useEffect(() => {
    if (!hasCards && cardsOnly) setCardsOnly(false);
  }, [hasCards, cardsOnly]);

  // Any content/layout change invalidates the previously generated image.
  useEffect(() => {
    imageRevision.current += 1;
    setResultImage(null);
    setSaveInfo(null);
    setCopied(false);
    setCopyFailed(false);
  }, [selected, includeMeta, includeStats, includeCards, cardsOnly, cardWidth, editedContent, messages]);

  useEffect(() => {
    if (editingKey && (cardsOnly || !selectedMessages.some((m) => m.shareKey === editingKey))) setEditingKey(null);
  }, [editingKey, selectedMessages, cardsOnly]);

  useEffect(() => {
    if (!open) return;
    const resize = () => { imageRevision.current += 1; setResultImage(null); };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, [open]);

  if (!open) return null;

  const toggle = (key: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
    setResultImage(null);
    setSaveInfo(null);
  };

  const generate = async () => {
    if (!previewRef.current || generating) return;
    const revision = imageRevision.current;
    setGenerating(true);
    setCopied(false);
    setSaveInfo(null);
    try {
      if (document.fonts?.ready) await document.fonts.ready;
      const dataUrl = await toPng(previewRef.current, {
        pixelRatio: 2,
        cacheBust: true,
        backgroundColor: "#ffffff",
        // 卡片用 mx-auto 在预览区居中，固定宽度档位下会算出左右 margin。
        // html-to-image 会把这个 margin 一起画进导出画布，导致整张卡片右移、
        // 右侧被裁掉（预览正常，只有导出异常）。导出时把 margin 归零。
        style: { margin: "0" },
        filter: (node) => !(node instanceof HTMLElement && node.dataset.shareControl === "true"),
      });
      if (imageRevision.current === revision) setResultImage(dataUrl);
    } catch (err) {
      console.error("生成分享图片失败", err);
      alert("生成图片失败，请重试");
    } finally {
      setGenerating(false);
    }
  };

  const downloadImage = async () => {
    if (!resultImage) return;
    const filename = `ethan-share-${Date.now()}.png`;
    try {
      const savedPath = await invoke<string>("save_share_image", { dataUrl: resultImage, filename });
      setSaveInfo({ path: savedPath, filename });
    } catch (err) {
      console.warn("Tauri 保存失败，降级为浏览器下载", err);
      const a = document.createElement("a");
      a.href = resultImage;
      a.download = filename;
      a.click();
      setSaveInfo({ path: null, filename });
    }
  };

  const openFolder = async () => {
    if (!saveInfo?.path) return;
    try {
      await invoke("reveal_item_in_dir", { path: saveInfo.path });
    } catch (err) {
      console.error("打开文件夹失败", err);
      alert("打开文件夹失败：" + err);
    }
  };

  const copyImage = async () => {
    if (!resultImage) return;
    setCopyFailed(false);
    try {
      if (isTauri()) {
        await invoke("copy_share_image", { dataUrl: resultImage });
      } else {
        await copyPngToBrowserClipboard(resultImage);
      }
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
      return;
    } catch {
      // 落到下方 fallback
    }
    // 剪贴板不可用或写入失败：明确提示，绝不声称已保存。
    setCopyFailed(true);
    setTimeout(() => setCopyFailed(false), 2500);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="flex h-[100dvh] w-full min-w-0 max-w-[1600px] flex-col overflow-hidden rounded-none border-0 border-border bg-background shadow-2xl sm:h-[90dvh] sm:rounded-xl sm:border"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 头部 */}
        <div className="flex items-center justify-between border-b border-border px-4 py-2.5 sm:px-5 sm:py-3">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold">
              <Share2 className="h-4 w-4" /> 分享对话
            </h2>
            <p className="mt-0.5 hidden text-xs text-muted-foreground sm:block">
              勾选要分享的消息，生成一张图片（可下载 / 复制到剪贴板）
            </p>
          </div>
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={onClose}
            className="size-8 rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
            title="关闭"
          >
            <X className="h-4 w-4" />
          </Button>
        </div>

        {/* 主体：左选右预览 */}
        <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
          {/* 移动端可折叠的消息选择条 */}
          <div className="flex items-center justify-between border-b border-border bg-muted/20 px-4 py-2 sm:hidden">
            <span className="text-xs text-muted-foreground">
              已选 <strong className="font-medium text-foreground">{selectedMessages.length}</strong> / {messages.length} 条消息
            </span>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-xs text-primary"
              onClick={() => setMobileSelectorOpen((v) => !v)}
            >
              {mobileSelectorOpen ? "收起选择" : "选择消息"}
            </Button>
          </div>

          {/* 左侧：消息勾选列表（移动端默认折叠，桌面端常驻） */}
          <div
            className={`${
              mobileSelectorOpen ? "block max-h-48" : "hidden"
            } w-full shrink-0 overflow-y-auto border-b border-border p-3 sm:block sm:max-h-none sm:w-56 sm:border-b-0 sm:border-r lg:w-64`}
          >
            <div className="mb-2 hidden text-xs font-medium text-muted-foreground sm:block">
              本会话 {messages.length} 条消息
            </div>
            <div className="space-y-1.5">
              {messages.map((m, i) => {
                const k = keyOf(m, i);
                const checked = selected.has(k);
                return (
                  <label
                    key={k}
                    className={`flex cursor-pointer gap-2 rounded-lg border p-2 text-xs transition-colors ${
                      checked
                        ? "border-primary/50 bg-primary/5"
                        : "border-transparent hover:bg-accent/50"
                    }`}
                  >
                    <Checkbox
                      checked={checked}
                      onCheckedChange={() => toggle(k)}
                      className="mt-0.5 shrink-0"
                    />
                    <div className="min-w-0">
                      <div className="font-medium text-foreground/80">
                        {m.role === "user" ? "我" : "Ethan"}
                      </div>
                      <div className="truncate text-muted-foreground">{snippet(m.content)}</div>
                    </div>
                  </label>
                );
              })}
            </div>
          </div>

          {/* 右侧：预览卡片（即导出内容） */}
          <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-muted/40">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-background/60 px-4 py-2">
              <div className="flex flex-wrap items-center gap-4">
                <label className={`flex items-center gap-1.5 text-xs text-muted-foreground ${cardsOnly ? "cursor-not-allowed opacity-40" : "cursor-pointer"}`}>
                  <Checkbox
                    checked={includeMeta}
                    disabled={cardsOnly}
                    onCheckedChange={setIncludeMeta}
                  />
                  显示角色与时间
                </label>
                <label className={`flex items-center gap-1.5 text-xs text-muted-foreground ${cardsOnly ? "cursor-not-allowed opacity-40" : "cursor-pointer"}`}>
                  <Checkbox
                    checked={includeStats}
                    disabled={cardsOnly}
                    onCheckedChange={setIncludeStats}
                  />
                  显示模型与耗时
                </label>
                {hasCards && (
                  <>
                    <label className={`flex items-center gap-1.5 text-xs text-muted-foreground ${cardsOnly ? "cursor-not-allowed opacity-40" : "cursor-pointer"}`}>
                      <Checkbox
                        checked={includeCards}
                        disabled={cardsOnly}
                        onCheckedChange={setIncludeCards}
                      />
                      包含卡片
                    </label>
                    <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
                      <Checkbox
                        checked={cardsOnly}
                        onCheckedChange={setCardsOnly}
                      />
                      只分享卡片
                    </label>
                  </>
                )}
              </div>
              <div className="hidden flex-wrap items-center gap-3 sm:flex">
                <span className="text-xs text-muted-foreground">已选 {selectedMessages.length} 条</span>
                <div className="inline-flex overflow-hidden rounded-md border border-border">
                  {SHARE_WIDTHS.map((w, i) => (
                    <Button
                      key={w.value}
                      variant={cardWidth === w.value ? "default" : "ghost"}
                      size="sm"
                      onClick={() => setCardWidth(w.value)}
                      title={w.desc}
                      className={`h-auto rounded-none px-2 py-0.5 text-[11px] font-normal leading-5 transition-colors ${
                        i > 0 ? "border-l border-border" : ""
                      } ${
                        cardWidth === w.value
                          ? "hover:bg-primary/90"
                          : "text-muted-foreground hover:bg-accent hover:text-foreground"
                      }`}
                    >
                      {w.label}
                    </Button>
                  ))}
                </div>
              </div>
            </div>
            <div className="min-h-0 min-w-0 flex-1 overflow-auto p-3 sm:p-5">
              {selectedMessages.length === 0 ? (
                <div className="flex h-full items-center justify-center text-sm text-muted-foreground">
                  请勾选至少一条消息
                </div>
              ) : cardsOnly ? (
                // 只分享卡片：沉浸式渲染，无文字/角色/时间/stats/footer
                <div
                  className="share-card mx-auto"
                  ref={previewRef}
                  style={{ width: cardWidth || "100%", maxWidth: "100%" }}
                >
                  <div className="share-card-inner share-cards-only">
                    {selectedMessages.map((m, idx) => {
                      const k = m.shareKey;
                      if (!m.a2ui || m.a2ui.length === 0) return null;
                      return (
                        <div key={k} className="share-msg-share-cards-only">
                          <A2uiCard surfaces={m.a2ui} />
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : (
                <div
                  className="share-card mx-auto"
                  ref={previewRef}
                  style={{ width: cardWidth || "100%", maxWidth: "100%" }}
                >
                  <div className="share-card-inner">
                    {selectedMessages.map((m, idx) => {
                      const k = m.shareKey;
                      const raw = editedContent[k] ?? m.content;
                      const display = m.role === "user"
                        ? raw.replace(/^(\[Uploaded file: [^\]]+\]\n)+\n?/, "")
                        : raw;
                      const isEditing = editingKey === k;
                      return (
                      <div key={k} className="share-msg">
                        <div className="share-msg-head">
                          {includeMeta && (
                            <span className={`share-role ${m.role}`}>
                              {m.role === "user" ? "我" : "Ethan"}
                            </span>
                          )}
                          {includeMeta && formatTime(m.created_at) && (
                            <span className="share-time">{formatTime(m.created_at)}</span>
                          )}
                          <button
                            type="button"
                            className="share-edit-btn"
                            data-share-control="true"
                            title={isEditing ? "完成编辑" : "编辑文字"}
                            disabled={generating}
                            onClick={() => setEditingKey(isEditing ? null : k)}
                          >
                            {isEditing ? <Eye className="h-3 w-3" /> : <Pencil className="h-3 w-3" />}
                          </button>
                        </div>
                        {isEditing ? (
                          <ShareMarkdownEditor
                            value={raw}
                            onChange={(value: string) =>
                              setEditedContent((prev) => ({ ...prev, [k]: value }))
                            }
                          />
                        ) : m.role === "user" ? (
                          <div className="share-user-text whitespace-pre-wrap">{display}</div>
                        ) : (
                          <MarkdownContent content={raw} variant="share" />
                        )}
                        {includeCards && m.a2ui && m.a2ui.length > 0 && (
                          <A2uiCard surfaces={m.a2ui} />
                        )}
                        {includeStats && m.role === "assistant" && (m.model || m.usage || m.ttfb_ms != null || m.total_ms != null) && (
                          <div className="share-stats">
                            {m.model && (
                              <span className="share-stat share-stat-model">
                                {m.model.split('/').pop() || m.model}
                              </span>
                            )}
                            {m.usage && (
                              <span
                                className="share-stat share-stat-tokens"
                                title={`输入 ${m.usage.input.toLocaleString()} / 输出 ${m.usage.output.toLocaleString()}${m.usage.cache > 0 ? ` / 缓存 ${m.usage.cache.toLocaleString()}` : ""}`}
                              >
                                <span>↑{fmtTokens(m.usage.input)}</span>
                                <span>↓{fmtTokens(m.usage.output)}</span>
                                {m.usage.cache > 0 && <span>⚡{fmtTokens(m.usage.cache)}</span>}
                              </span>
                            )}
                            {m.ttfb_ms != null && (
                              <span className="share-stat share-stat-ttfb" title={`首字耗时 ${m.ttfb_ms}ms`}>
                                TTFB {m.ttfb_ms < 1000 ? `${m.ttfb_ms}ms` : `${(m.ttfb_ms / 1000).toFixed(1)}s`}
                              </span>
                            )}
                            {m.total_ms != null && (
                              <span className="share-stat share-stat-total" title={`总耗时 ${m.total_ms}ms`}>
                                总 {fmtDur(m.total_ms)}
                              </span>
                            )}
                            {m.ttfb_ms != null && m.total_ms != null && m.total_ms > m.ttfb_ms && (
                              <span className="share-stat share-stat-gen" title={`实际生成耗时 ${m.total_ms - m.ttfb_ms}ms`}>
                                生成 {fmtDur(m.total_ms - m.ttfb_ms)}
                              </span>
                            )}
                          </div>
                        )}
                        {idx < selectedMessages.length - 1 && <div className="share-divider" />}
                      </div>
                      );
                    })}
                    {includeMeta && <div className="share-foot">
                      <span className="share-logo">Ethan</span>
                      <span className="share-sub">
                        {selectedMessages.length} 条对话 · 由 Ethan 整理
                      </span>
                    </div>}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* 底部操作条 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 pb-[max(0.625rem,env(safe-area-inset-bottom))] sm:gap-3 sm:px-5 sm:py-3">
          <div className="min-w-0 flex-1 text-xs">
            {saveInfo ? (
              <div className="flex items-center gap-2">
                <Check className="h-3.5 w-3.5 shrink-0 text-green-600" />
                <span className="break-all text-muted-foreground" title={saveInfo.path ?? saveInfo.filename}>
                  {saveInfo.path
                    ? `已保存到 ${saveInfo.path}`
                    : `已下载到浏览器默认下载目录（${saveInfo.filename}）`}
                </span>
                {saveInfo.path && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-auto shrink-0 gap-1 px-2 py-1 text-xs font-normal"
                    onClick={openFolder}
                    title="在文件夹中显示"
                  >
                    <FolderOpen className="h-3 w-3" />
                    在文件夹中显示
                  </Button>
                )}
              </div>
            ) : copyFailed ? (
              <div className="flex items-center gap-1.5 text-red-600">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                <span>{isTauri() ? "系统剪贴板写入失败，请重试或点击「保存图片」。" : "复制失败：浏览器需使用 HTTPS/localhost 并允许剪贴板；也可保存图片。"}</span>
              </div>
            ) : resultImage ? (
              <span className="text-muted-foreground">
                图片已生成，尚未保存。可复制或点击「保存图片」。
              </span>
            ) : (
              <span className="text-muted-foreground">
                生成只预览，不会自动保存。点击「保存图片」后会显示完整保存路径。
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {resultImage && (
              <Button
                variant="outline"
                className={`gap-1.5 px-3 text-sm ${
                  copyFailed
                    ? "border-red-400 text-red-600"
                    : "border-border hover:bg-accent"
                }`}
                onClick={copyImage}
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? "已复制" : copyFailed ? "复制失败" : "复制图片"}
              </Button>
            )}
            {resultImage ? (
              <Button
                className="gap-1.5 px-4 text-sm hover:opacity-90"
                onClick={downloadImage}
              >
                保存图片
              </Button>
            ) : (
              <Button
                className="gap-1.5 px-4 text-sm hover:opacity-90"
                onClick={generate}
                disabled={generating || editingKey !== null || selectedMessages.length === 0}
              >
                {generating && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {generating ? "生成中…" : "生成图片"}
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
