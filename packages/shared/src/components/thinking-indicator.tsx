"use client";

import { cn } from "../lib/utils";

/**
 * 流式「思考中 / 等待首字」指示。
 *
 * 设计：三颗错落呼吸的圆点 + 可选文案，比单根闪烁光标更明确地表达
 * 「模型在想，没卡死」。放在气泡正文流的起始位置（视觉上方），而不是
 * 缩在底部一根小竖条。
 */
export function ThinkingIndicator({
  label = "思考中",
  showLabel = true,
  className,
}: {
  label?: string;
  showLabel?: boolean;
  className?: string;
}) {
  return (
    <span
      role="status"
      aria-live="polite"
      aria-label={showLabel ? undefined : label}
      className={cn("inline-flex items-center gap-2 py-1 select-none", className)}
    >
      <span className="inline-flex items-center gap-1" aria-hidden>
        <span className="h-2 w-2 rounded-full bg-primary/70 animate-bounce [animation-duration:0.9s]" style={{ animationDelay: "0ms" }} />
        <span className="h-2 w-2 rounded-full bg-primary/70 animate-bounce [animation-duration:0.9s]" style={{ animationDelay: "150ms" }} />
        <span className="h-2 w-2 rounded-full bg-primary/70 animate-bounce [animation-duration:0.9s]" style={{ animationDelay: "300ms" }} />
      </span>
      {showLabel && (
        <span className="text-xs font-medium text-muted-foreground/80">
          {label}
          <span className="inline-block w-[1.1em] text-left">…</span>
        </span>
      )}
    </span>
  );
}

/**
 * 判断流式正文是否「没有任何可见文本」。
 *
 * 不能只用 `!content`：后端/前端会塞入 `_💭 思考中…_` 这类 markdown 占位，
 * 也可能只有空白或换行；此时严格空串判定失效，UI 会误走「已吐字」分支，
 * 只剩一根孤零零的光标 + 被空段落撑高的气泡。剥掉 markdown 强调/标记与
 * 常见占位后再判断。
 */
export function hasVisibleText(content: string | null | undefined): boolean {
  if (!content) return false;
  const stripped = content
    .replace(/```[^\n]*|```/g, " ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[#>*_`~|-]/g, " ")
    .replace(/💭|⏳|🔄/g, " ")
    .replace(/思考中|模型重试中|任务仍在运行中/g, " ");
  // 只剩标点/省略号/空白（如「…」）不算可见正文；要有字母、数字或 CJK 才算。
  return /[\p{L}\p{N}]/u.test(stripped);
}
