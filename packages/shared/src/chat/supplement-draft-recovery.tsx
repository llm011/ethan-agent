"use client";

import { useRef } from "react";
import { Button } from "../ui/button";
import { Textarea } from "../ui/textarea";

export interface RejectedSupplement {
  draft: string;
  error: string;
}

/** Keep rejected text separate from the normal composer and never send it here. */
export function SupplementDraftRecovery({ supplement, onDiscard }: {
  supplement: RejectedSupplement;
  onDiscard: () => void;
}) {
  const draftRef = useRef<HTMLTextAreaElement>(null);
  return (
    <section className="mx-auto mb-2 max-w-3xl px-4" aria-label="补充信息草稿恢复">
      <div className="space-y-2 rounded-lg border border-border p-2">
        <p role="alert" className="break-words text-sm text-destructive">
          补充信息未发送：{supplement.error}。可选中并复制草稿。
        </p>
        <Textarea ref={draftRef} aria-label="未发送的补充信息草稿" value={supplement.draft} readOnly rows={2} />
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => {
            draftRef.current?.focus();
            draftRef.current?.select();
          }}>选中草稿</Button>
          <Button variant="ghost" size="sm" onClick={onDiscard}>丢弃草稿</Button>
        </div>
      </div>
    </section>
  );
}
