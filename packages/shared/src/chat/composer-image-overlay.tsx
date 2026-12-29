"use client";

import { useLayoutEffect, useRef } from "react";
import { ImageAttachmentStrip } from "./image-attachment-strip";
import type { PendingFile } from "./types";

export function ComposerImageOverlay({ files, onFilesChange }: {
  files: PendingFile[];
  onFilesChange: (files: PendingFile[]) => void;
}) {
  const images = files.flatMap((file, index) => file.isImage && file.dataUrl
    ? [{ url: file.dataUrl, title: file.name, index }] : []);
  const hasImages = images.length > 0;
  const overlayRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const overlay = overlayRef.current;
    const messageList = overlay?.parentElement;
    if (!overlay || !messageList) return;
    // Leave room to scroll the final message clear of the thumbnails. Do not
    // move the conversation when attaching an image, even when already at the end.
    const syncInset = () => messageList.style.setProperty("--composer-image-inset", `${overlay.offsetHeight}px`);
    syncInset();
    const observer = new ResizeObserver(syncInset);
    observer.observe(overlay);
    return () => {
      observer.disconnect();
      messageList.style.removeProperty("--composer-image-inset");
    };
  }, [hasImages]);

  if (!hasImages) return null;
  return (
    <div
      ref={overlayRef}
      // Percentages are relative to the conversation, not the whole window.
      // Keep at least half of a short conversation readable, and 5rem where possible.
      className="pointer-events-none absolute inset-x-0 bottom-0 z-10 mx-auto max-h-[min(25vh,50%,max(1.5rem,calc(100%_-_5rem)))] max-w-[50rem] overflow-y-auto px-4"
    >
      <div className="mx-auto max-w-3xl pb-2">
        <ImageAttachmentStrip images={images} onRemove={(i) => {
          const { url, index } = images[i];
          if (url.startsWith("blob:")) URL.revokeObjectURL(url);
          onFilesChange(files.filter((_, fileIndex) => fileIndex !== index));
        }} />
      </div>
    </div>
  );
}
