"use client";

import { useEffect, useState } from "react";
import { ImageAttachmentStrip } from "./image-attachment-strip";
import type { PendingSupplement } from "./supplement-images";

export function PendingSupplementImages({ sessionId, item, fetchImage }: {
  sessionId: string;
  item: PendingSupplement;
  fetchImage: (sessionId: string, runId: string, id: string, index: number, signal: AbortSignal) => Promise<Blob>;
}) {
  const [pictures, setPictures] = useState<{ url: string; title: string }[]>([]);
  const { id, image_count: count, image_run_id: runId } = item;
  useEffect(() => {
    const controller = new AbortController();
    const urls: string[] = [];
    setPictures([]);
    if (!runId || !count) return;
    void Promise.all(Array.from({ length: count }, async (_, index) => {
      try {
        const blob = await fetchImage(sessionId, runId, id, index, controller.signal);
        if (controller.signal.aborted) return [];
        const url = URL.createObjectURL(blob);
        urls.push(url);
        return [{ url, title: `补充图片 ${index + 1}` }];
      } catch { return []; }
    })).then(results => { if (!controller.signal.aborted) setPictures(results.flat()); });
    return () => { controller.abort(); urls.forEach(url => URL.revokeObjectURL(url)); };
  }, [sessionId, id, count, runId, fetchImage]);
  return pictures.length ? <ImageAttachmentStrip images={pictures} /> : <span>图片附件（{count}）</span>;
}
