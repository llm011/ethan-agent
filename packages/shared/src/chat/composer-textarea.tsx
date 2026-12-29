"use client";

import type { ComponentProps, KeyboardEvent } from "react";
import { cn } from "../lib/utils";
import { Textarea } from "../ui/textarea";

/** The chat shell owns the border and focus treatment for these embedded fields. */
export function ComposerTextarea({ className, ...props }: ComponentProps<"textarea">) {
  return (
    <Textarea
      {...props}
      data-composer-field=""
      className={cn(
        "rounded-none border-0 bg-transparent text-foreground shadow-none placeholder:text-muted-foreground focus-visible:ring-0 focus-visible:outline-none dark:bg-transparent",
        className,
      )}
    />
  );
}

export function isSupplementSubmitKey(event: KeyboardEvent<HTMLTextAreaElement>): boolean {
  // Safari can dispatch the IME-confirm Enter with isComposing already false.
  return event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229;
}
