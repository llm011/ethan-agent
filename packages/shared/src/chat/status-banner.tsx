/**
 * Assistant 消息的终态提示条：中断（interrupted）与未完成（incomplete）。
 *
 * 双端（Desktop Tauri / Web Next）共用同一套状态语义与文案，避免一端
 * 把「模型承诺动作却没执行」显示成「已中断/网络断流」。
 *
 * - interrupted：取消/错误/重启标记，琥珀色，文案可能来自 error；
 * - incomplete：模型正常结束但未兑现即时动作承诺（补偿一次仍如此），
 *   橙色、中性措辞，同样提供「继续执行」。
 *
 * 两者都只在非流式时展示；isStreaming 由调用方保证。
 */
import React from "react";

export interface StatusBannerProps {
  status: string;
  error?: string;
  hasContent?: boolean;
  onResume?: () => void;
  resumeLabel?: string;
}

const DEFAULT_INCOMPLETE_TEXT =
  "模型只说明了将要执行的动作，却没有实际调用工具，本轮未完成。";

function ResumeButton({ onResume, label }: { onResume?: () => void; label: string }) {
  if (!onResume) return null;
  return (
    <button
      type="button"
      onClick={onResume}
      className="ml-auto text-xs px-2.5 py-1 rounded-full bg-blue-500/10 text-blue-600 dark:text-blue-400 hover:bg-blue-500/20 transition-colors inline-flex items-center gap-1 shrink-0"
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="h-3 w-3"
        aria-hidden
      >
        <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
        <path d="M3 3v5h5" />
      </svg>
      {label}
    </button>
  );
}

export function ChatStatusBanner({
  status,
  error,
  hasContent = false,
  onResume,
  resumeLabel = "继续执行",
}: StatusBannerProps) {
  if (status === "interrupted") {
    const text = error
      ? `任务已中断：${error}`
      : hasContent
        ? "这条回复已中断，以下内容可能不完整"
        : "任务已中断，未生成最终结果";
    return (
      <div
        role="status"
        className="flex items-center gap-2 mt-2 mb-1 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2"
      >
        <span className="text-xs text-amber-700 dark:text-amber-400 inline-flex items-center gap-1.5">
          <span className="shrink-0" aria-hidden>
            ⚠️
          </span>
          {text}
        </span>
        <ResumeButton onResume={onResume} label={resumeLabel} />
      </div>
    );
  }

  if (status === "incomplete") {
    return (
      <div
        role="status"
        className="flex items-center gap-2 mt-2 mb-1 rounded-lg border border-orange-500/30 bg-orange-500/10 px-3 py-2"
      >
        <span className="text-xs text-orange-700 dark:text-orange-300 inline-flex items-center gap-1.5">
          <span className="shrink-0" aria-hidden>
            ⏸️
          </span>
          {error || DEFAULT_INCOMPLETE_TEXT}
        </span>
        <ResumeButton onResume={onResume} label={resumeLabel} />
      </div>
    );
  }

  return null;
}

export default ChatStatusBanner;
