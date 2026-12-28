"use client";

import { useRef } from "react";
import { Button } from "../ui/button";
import { Textarea } from "../ui/textarea";

import { supplementFailureText } from "./supplement-error";
import type { RejectedSupplement } from "./use-rejected-supplements";

/** Keep rejected text separate from the normal composer and never send it here. */
export function SupplementDraftRecovery({ supplements, memoryOnly, onDiscard }: {
  supplements: RejectedSupplement[];
  memoryOnly: boolean;
  onDiscard: (id: string) => void;
}) {
  return (
    <section className="mx-auto mb-2 max-h-[25vh] max-w-3xl space-y-2 overflow-y-auto px-4" aria-label="补充信息草稿恢复">
      {memoryOnly && <p role="status" className="text-sm text-muted-foreground">草稿仅保留在当前页面，请在刷新或离开页面前复制。</p>}
      {supplements.map(supplement => (
        <RejectedDraft key={supplement.id} supplement={supplement} onDiscard={() => onDiscard(supplement.id)} />
      ))}
    </section>
  );
}

function RejectedDraft({ supplement, onDiscard }: { supplement: RejectedSupplement; onDiscard: () => void }) {
  const draftRef = useRef<HTMLTextAreaElement>(null);
  return (
    <div className="space-y-2 rounded-lg border border-border p-2" role="group" aria-label="未发送的补充草稿">
      <p role="alert" className="break-words text-sm text-destructive">
        补充信息未发送：{supplementFailureText(supplement.failure)}。可选中并复制草稿。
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
  );
}
