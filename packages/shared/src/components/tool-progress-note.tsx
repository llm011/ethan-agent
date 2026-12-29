import { useEffect, useId, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import { useConversationFindActive } from "../chat/conversation-find";
import { Button } from "../ui/button";

/** One plain-text description. Let the browser wrap and place the ellipsis
 * so the preview matches the actual font, language and available width. */
export function ToolProgressNote({ text, isResultPreview = false }: { text: string; isResultPreview?: boolean }) {
  const finding = useConversationFindActive();
  const textId = useId();
  const previewNoticeId = `${textId}-limit`;
  const measureRef = useRef<HTMLSpanElement>(null);
  const [overflows, setOverflows] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    const probe = measureRef.current;
    if (!probe) return;
    const measure = () => {
      // Measure at the full available width, regardless of whether the button's
      // grid column is visible. Reserving space can't create an expand button.
      const twoLines = 2 * parseFloat(getComputedStyle(probe).lineHeight);
      const overflowing = probe.scrollHeight > twoLines + 0.5;
      setOverflows(overflowing);
      if (!overflowing) setExpanded(false);
    };
    measure();
    const resize = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : undefined;
    resize?.observe(probe);
    document.fonts?.addEventListener("loadingdone", measure);
    return () => {
      resize?.disconnect();
      document.fonts?.removeEventListener("loadingdone", measure);
    };
  }, [text]);

  const canToggle = overflows && !finding;
  const compact = canToggle && !expanded;
  // Native _preview keeps 200 Unicode code points and appends an ellipsis.
  // Legacy events have no truncation flag, so an exact match is only a hint.
  const atSourceLimit = isResultPreview && text.endsWith("…") && Array.from(text).length >= 201;
  const showPreviewNotice = atSourceLimit || (isResultPreview && expanded);
  const textLayout = "text-sm leading-5 wrap-anywhere";
  return (
    <div className="min-w-0 border-l border-border/60 pl-2" data-tool-progress-note>
      <div className="relative grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-end gap-x-1">
        <span
          ref={measureRef}
          aria-hidden="true"
          data-note={text}
          className={`pointer-events-none invisible absolute inset-x-0 top-0 line-clamp-2 select-none before:content-[attr(data-note)] ${textLayout}`}
        />
        <p
          id={textId}
          aria-describedby={showPreviewNotice ? previewNoticeId : undefined}
          className={`min-w-0 select-text text-foreground/75 ${textLayout} ${compact ? "col-start-1" : "col-span-2"} ${expanded || finding ? "" : "line-clamp-2"}`}
        >
          {text}
        </p>
        {canToggle && (
          <Button
            type="button"
            variant="link"
            size="xs"
            aria-label={expanded ? "收起进展说明" : "展开进展说明"}
            aria-controls={textId}
            aria-describedby={showPreviewNotice ? previewNoticeId : undefined}
            aria-expanded={expanded}
            onClick={() => setExpanded(value => !value)}
            className={`cursor-pointer justify-self-start text-muted-foreground hover:text-foreground ${expanded
              ? "col-span-2 mt-0.5 h-6 px-1.5 font-normal"
              : "col-start-2 size-5 p-0"}`}
          >
            {expanded ? "收起 ↑" : <ChevronDown aria-hidden="true" className="size-3" />}
          </Button>
        )}
      </div>
      {showPreviewNotice && (
        <div id={previewNoticeId} className="mt-0.5 text-xs leading-4 text-muted-foreground">
          {atSourceLimit ? "已到来源预览上限，后续内容可能已截断" : "仅显示来源提供的进展预览"}
        </div>
      )}
    </div>
  );
}
