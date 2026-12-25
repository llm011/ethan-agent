
import { useState, useEffect, useCallback, useRef } from "react";
import { ChevronLeft, ChevronRight, X, ZoomIn, ZoomOut } from "lucide-react";
import { Dialog, DialogContent } from "../ui/dialog";

export interface LightboxImage {
  url: string;
  title?: string;
  source?: string;
  html?: string;
}

interface LightboxProps {
  images: LightboxImage[];
  index: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onIndexChange?: (index: number) => void;
}

const ZOOM_MIN = 0.5;
const ZOOM_MAX = 4;
const ZOOM_STEP = 0.3;

export function Lightbox({ images, index, open, onOpenChange, onIndexChange }: LightboxProps) {
  const total = images.length;
  const current = total > 0 ? images[Math.min(index, total - 1)] : null;
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [hint, setHint] = useState("");
  const hintTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const dragRef = useRef<{ startX: number; startY: number; panX: number; panY: number } | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open) { setZoom(1); setPan({ x: 0, y: 0 }); }
  }, [open, index]);

  const showHint = useCallback((text: string) => {
    setHint(text);
    if (hintTimer.current) clearTimeout(hintTimer.current);
    hintTimer.current = setTimeout(() => setHint(""), 1500);
  }, []);

  const goPrev = useCallback(() => {
    if (total <= 1) return;
    const next = (index - 1 + total) % total;
    if (next === total - 1) showHint("已是第一张，从末尾继续");
    onIndexChange?.(next);
  }, [index, total, onIndexChange, showHint]);

  const goNext = useCallback(() => {
    if (total <= 1) return;
    const next = (index + 1) % total;
    if (next === 0) showHint("已是最后一张，从头开始");
    onIndexChange?.(next);
  }, [index, total, onIndexChange, showHint]);

  const zoomIn = useCallback(() => {
    setZoom((z) => Math.min(z + ZOOM_STEP, ZOOM_MAX));
  }, []);

  const zoomOut = useCallback(() => {
    setZoom((z) => {
      const next = Math.max(z - ZOOM_STEP, ZOOM_MIN);
      if (next <= 1) setPan({ x: 0, y: 0 });
      return next;
    });
  }, []);

  const handleWheel = useCallback((e: React.WheelEvent) => {
    e.preventDefault();
    if (e.deltaY < 0) zoomIn();
    else zoomOut();
  }, [zoomIn, zoomOut]);

  // 夹取平移量：放大后拖动最多把图拖到边缘，不会整张拖出视野
  const clampPan = useCallback((x: number, y: number, z: number) => {
    const maxPan = Math.max(0, (z - 1) * 300);
    return {
      x: Math.max(-maxPan, Math.min(maxPan, x)),
      y: Math.max(-maxPan, Math.min(maxPan, y)),
    };
  }, []);

  const handlePointerDown = useCallback((e: React.PointerEvent) => {
    if (zoom <= 1) return;
    e.preventDefault();
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
    dragRef.current = { startX: e.clientX, startY: e.clientY, panX: pan.x, panY: pan.y };
  }, [zoom, pan]);

  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    if (!dragRef.current) return;
    const dx = e.clientX - dragRef.current.startX;
    const dy = e.clientY - dragRef.current.startY;
    setPan(clampPan(dragRef.current.panX + dx, dragRef.current.panY + dy, zoom));
  }, [clampPan, zoom]);

  const handlePointerUp = useCallback(() => {
    dragRef.current = null;
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); onOpenChange(false); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); goPrev(); }
      else if (e.key === "ArrowRight") { e.preventDefault(); goNext(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); zoomIn(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); zoomOut(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, goPrev, goNext, zoomIn, zoomOut, onOpenChange]);

  const handleDoubleClick = useCallback(() => {
    if (zoom > 1) {
      setZoom(1);
      setPan({ x: 0, y: 0 });
    } else {
      setZoom(2);
    }
  }, [zoom]);

  if (!current) return null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        aria-label="图片预览"
        className="max-w-none sm:max-w-none w-screen h-screen p-0 gap-0 bg-black/95 rounded-none border-none ring-0"
        onClick={(e) => {
          if (e.target === e.currentTarget) onOpenChange(false);
        }}
      >
        {/* 关闭按钮：必须钉在右上角。
            坑：Tailwind 的 `right-*` 值和 `left-*` 值共用同名候选（right-3 / left-3 都是 0.75rem），
            而 DialogContent 自带的默认关闭按钮是 `absolute top-2 right-2` → 两个主题键相同，
            后者按工具类排序胜出，right 直接失效、只剩 top 生效，按钮就跑到左上角。
            所以这里不再用 right-*，改用固定定位值直接写 inline style。 */}
        <button
          type="button"
          onClick={() => onOpenChange(false)}
          className="absolute left-auto top-3 z-10 p-1.5 rounded-full bg-black/50 text-white hover:bg-black/70 transition-colors"
          style={{ right: "0.75rem" }}
          aria-label="关闭"
        >
          <X className="h-5 w-5" />
        </button>

        {/* 右上角图片计数器 */}
        {total > 1 && (
          <div className="absolute top-3 right-14 z-10 px-2.5 py-1 rounded-full bg-black/50 text-white text-xs tabular-nums">
            {index + 1} / {total}
          </div>
        )}

        {/* 缩放按钮 */}
        <div className="absolute top-3 left-3 z-10 flex gap-1.5">
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); zoomOut(); }}
            className="p-1.5 rounded-full bg-black/50 text-white hover:bg-black/70 transition-colors"
            aria-label="缩小"
          >
            <ZoomOut className="h-4 w-4" />
          </button>
          <span className="flex items-center px-1.5 text-white/80 text-xs tabular-nums">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); zoomIn(); }}
            className="p-1.5 rounded-full bg-black/50 text-white hover:bg-black/70 transition-colors"
            aria-label="放大"
          >
            <ZoomIn className="h-4 w-4" />
          </button>
        </div>

        {/* 循环提示 */}
        {hint && (
          <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 z-20 px-4 py-2 rounded-lg bg-black/70 text-white text-sm pointer-events-none animate-pulse">
            {hint}
          </div>
        )}

        {/* 左右切换按钮 */}
        {total > 1 && (
          <>
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); goPrev(); }}
              className="absolute left-3 top-1/2 -translate-y-1/2 z-10 p-2 rounded-full bg-black/50 text-white hover:bg-black/70 transition-colors"
              aria-label="上一张"
            >
              <ChevronLeft className="h-6 w-6" />
            </button>
            <button
              type="button"
              onClick={(e) => { e.stopPropagation(); goNext(); }}
              className="absolute right-3 top-1/2 -translate-y-1/2 z-10 p-2 rounded-full bg-black/50 text-white hover:bg-black/70 transition-colors"
              aria-label="下一张"
            >
              <ChevronRight className="h-6 w-6" />
            </button>
          </>
        )}

        {/* 图片本体 */}
        <div
          ref={containerRef}
          className="flex items-center justify-center w-full h-full select-none"
          style={{ cursor: zoom > 1 ? "grab" : "default" }}
          onClick={(e) => e.stopPropagation()}
          onWheel={handleWheel}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onDoubleClick={handleDoubleClick}
        >
          {current.html ? (
            <div
              dangerouslySetInnerHTML={{ __html: current.html }}
              className="w-full h-full overflow-auto bg-white flex items-center justify-center p-6 transition-transform duration-150 [&>svg]:max-w-full [&>svg]:max-h-full [&>svg]:w-auto [&>svg]:h-auto"
              style={{ transform: `scale(${zoom}) translate(${pan.x / zoom}px, ${pan.y / zoom}px)` }}
            />
          ) : (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={current.url}
              alt={current.title || ""}
              draggable={false}
              className="max-w-[90vw] max-h-[90vh] object-contain transition-transform duration-150"
              style={{ transform: `scale(${zoom}) translate(${pan.x / zoom}px, ${pan.y / zoom}px)` }}
            />
          )}
        </div>

        {/* 底部标题与来源 */}
        {(current.title || current.source) && (
          <div className="absolute bottom-0 left-0 right-0 px-4 py-3 bg-gradient-to-t from-black/80 to-transparent text-white pointer-events-none">
            {current.title && (
              <div className="text-sm font-medium line-clamp-2">{current.title}</div>
            )}
            {current.source && (
              <div className="text-xs text-white/70 mt-0.5">来源：{current.source}</div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
