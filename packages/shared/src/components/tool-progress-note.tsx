import { useEffect, useId, useRef, useState } from "react";
import { useConversationFindActive } from "../chat/conversation-find";
import { Button } from "../ui/button";

/** One plain-text description. Let the browser wrap and place the ellipsis
 * so the preview matches the actual font, language and available width. */
export function ToolProgressNote({ text }: { text: string }) {
  const finding = useConversationFindActive();
  const textId = useId();
  const textRef = useRef<HTMLParagraphElement>(null);
  const [overflows, setOverflows] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    const el = textRef.current;
    if (!el) return;
    const measure = () => {
      const twoLines = 2 * parseFloat(getComputedStyle(el).lineHeight);
      const overflowing = el.scrollHeight > twoLines + 0.5;
      setOverflows(overflowing);
      if (!overflowing) setExpanded(false);
    };
    measure();
    const resize = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : undefined;
    resize?.observe(el);
    document.fonts?.addEventListener("loadingdone", measure);
    return () => {
      resize?.disconnect();
      document.fonts?.removeEventListener("loadingdone", measure);
    };
  }, [text]);

  return (
    <div className="relative min-w-0 border-l border-border/60 pl-2" data-tool-progress-note>
      <p
        ref={textRef}
        id={textId}
        className={`text-sm leading-5 text-foreground/75 wrap-anywhere ${expanded || finding ? "" : "line-clamp-2"}`}
      >
        {text}
      </p>
      {overflows && !finding && (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          aria-label={expanded ? "收起进展说明" : "展开进展说明"}
          aria-controls={textId}
          aria-expanded={expanded}
          onClick={() => setExpanded(value => !value)}
          // The collapsed hit area covers the browser's ellipsis on line two,
          // without overlaying another glyph or rendering a second text copy.
          className={expanded
            ? "mt-0.5 h-6 px-1.5 font-normal text-muted-foreground"
            : "absolute inset-x-0 bottom-0 h-5 w-full cursor-pointer p-0 hover:bg-transparent"}
        >
          {expanded ? "收起 ↑" : null}
        </Button>
      )}
    </div>
  );
}
