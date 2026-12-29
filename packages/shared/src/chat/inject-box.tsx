"use client";

import { useEffect, useRef, useState } from "react";
import { Paperclip, Plus as PlusIcon, Send as SendIcon } from "lucide-react";
import { Button } from "../ui/button";
import { ComposerTextarea, isSupplementSubmitKey } from "./composer-textarea";
import { supplementAckUnknown } from "./supplement-error";
import { makeTempId } from "./history";
import { ImageAttachmentStrip } from "./image-attachment-strip";
import { prepareSupplementImages, readSupplementImage, SUPPLEMENT_IMAGE_TYPES, type SupplementDraftImage } from "./supplement-images";
import type { SubmitSupplement } from "./use-rejected-supplements";

export function InjectBox({ onInject, onOpenChange, imageRunId, imageCapability }: { onInject: SubmitSupplement; onOpenChange?: (open: boolean) => void; imageRunId?: string; imageCapability?: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [uncertain, setUncertain] = useState(false);
  const uncertainRef = useRef(false);
  const submissionId = useRef<string | undefined>(undefined);
  const [status, setStatus] = useState<{ kind: "ok" | "err"; msg: string } | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [images, setImages] = useState<SupplementDraftImage[]>([]);
  const attached = useRef<SupplementDraftImage[]>([]);
  const attachedRun = useRef<string | undefined>(undefined);
  useEffect(() => () => { attached.current.forEach(image => URL.revokeObjectURL(image.url)); attached.current = []; }, []);
  useEffect(() => {
    if (!attached.current.length || attachedRun.current === imageCapability) return;
    setText("");
    setUncertain(false);
    uncertainRef.current = false;
    attached.current.forEach(image => URL.revokeObjectURL(image.url));
    attached.current = [];
    attachedRun.current = undefined;
    submissionId.current = undefined;
    setImages([]);
    setStatus({ kind: "err", msg: "任务已改变，请重新选择补充图片" });
  }, [imageCapability]);

  const updateImages = (next: SupplementDraftImage[]) => {
    attached.current.filter(image => !next.includes(image)).forEach(image => URL.revokeObjectURL(image.url));
    attached.current = next;
    attachedRun.current = next.length ? imageCapability : undefined;
    submissionId.current = undefined;
    setImages(next);
  };
  const addImages = (files: File[]) => {
    if (!imageCapability || sendingRef.current || uncertainRef.current || !files.length) return;
    try {
      updateImages([...attached.current, ...prepareSupplementImages(files, attached.current)]);
      setStatus(null);
    } catch (error) {
      setStatus({ kind: "err", msg: error instanceof Error ? error.message : "无法添加图片" });
    }
  };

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
    if (uncertainRef.current) return;
    const content = text.trim();
    const selected = attached.current;
    if ((!content && !selected.length) || (selected.length && (!imageRunId || !imageCapability || attachedRun.current !== imageCapability)) || sendingRef.current) return;
    sendingRef.current = true;
    setSending(true);
    setStatus(null);
    try {
      const id = submissionId.current ??= makeTempId();
      const res = imageRunId && imageCapability && selected.length
        ? await onInject(content, text, id, { runId: imageRunId, capability: imageCapability, images: await Promise.all(selected.map(({ file }) => readSupplementImage(file))) })
        : await onInject(content, text, id);
      if (res.ok) {
        submissionId.current = undefined;
        setText("");
        updateImages([]);
        setStatus({ kind: "ok", msg: "已加入上下文，下一轮调用模型时读取" });
      } else if (res.uncertain) {
        uncertainRef.current = true;
        setUncertain(true);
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
      {images.length > 0 && <ImageAttachmentStrip
        images={images.map(image => ({ url: image.url, title: image.file.name }))}
        onRemove={sending || uncertain ? undefined : index => updateImages(attached.current.filter((_, i) => i !== index))}
      />}
      <ComposerTextarea
        ref={taRef}
        aria-label="补充信息"
        readOnly={sending || uncertain}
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
        onPaste={(e) => {
          if (!imageCapability) return;
          const files = Array.from(e.clipboardData.files);
          if (!files.length) return;
          e.preventDefault();
          addImages(files);
        }}
        onKeyDown={(e) => {
          if (!isSupplementSubmitKey(e)) return;
          e.preventDefault();
          if (!e.repeat) void handleSubmit();
        }}
      />
      <div className="flex justify-between items-center mt-1 gap-1.5">
        <div className="text-xs min-h-[1em]">
          {uncertain && <span role="alert">{supplementAckUnknown}</span>}
          {status && (
            <span role={status.kind === "err" ? "alert" : "status"} className={status.kind === "ok" ? "text-green-600/70 dark:text-green-400/70" : "text-red-600/70 dark:text-red-400/70"}>
              {status.kind === "ok" ? "✓ " : "⚠ "}{status.msg}
            </span>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap gap-1.5">
          {imageCapability && <>
            <Button variant="ghost" size="sm" className="h-auto px-2 py-0.5 text-xs" disabled={sending || uncertain}
              onClick={() => picker.current?.click()} aria-label="添加补充图片">
              <Paperclip className="h-3 w-3" />
            </Button>
            <input ref={picker} type="file" tabIndex={-1} className="hidden" multiple accept={SUPPLEMENT_IMAGE_TYPES}
              onChange={(e) => { addImages(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
          </>}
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
            disabled={sending || uncertain || (!text.trim() && !images.length)}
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
