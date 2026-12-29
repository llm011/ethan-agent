"use client";

import { useState } from "react";
import { X } from "lucide-react";
import { Button } from "../ui/button";
import { Lightbox } from "./lightbox";

interface AttachmentThumbnail {
  url: string;
  title: string;
}

/** Only the thumbnail and its remove button are hit targets, not the row or gaps. */
export function ImageAttachmentStrip({ images, onRemove }: {
  images: AttachmentThumbnail[];
  onRemove?: (index: number) => void;
}) {
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const index = images.findIndex((image) => image.url === previewUrl);
  if (!images.length) return null;
  return (
    <>
      <div className="pointer-events-none flex min-w-0 flex-wrap gap-2 pt-1 pr-1" role="group" aria-label="图片附件">
        {images.map(({ url, title }, i) => (
          <div key={`${url}-${i}`} className="relative">
            <Button
              type="button"
              variant="ghost"
              aria-label={`预览 ${title}`}
              onClick={() => setPreviewUrl(url)}
              className="pointer-events-auto block size-14 overflow-hidden rounded-md border border-border p-0 sm:size-16"
            >
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={url} alt="" className="size-full object-cover" />
            </Button>
            {onRemove && (
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                aria-label={`移除 ${title}`}
                onClick={() => onRemove(i)}
                className="pointer-events-auto absolute -top-1 -right-1 size-5 rounded-full border border-border bg-background p-0 text-muted-foreground hover:bg-background hover:text-foreground"
              >
                <X className="size-3" />
              </Button>
            )}
          </div>
        ))}
      </div>
      {index !== -1 && (
        <Lightbox
          images={images}
          index={index}
          open
          onOpenChange={(open) => { if (!open) setPreviewUrl(null); }}
          onIndexChange={(i) => setPreviewUrl(images[i]?.url ?? null)}
        />
      )}
    </>
  );
}
