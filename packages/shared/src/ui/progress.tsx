import * as React from "react"
import { Progress as PrismProgress } from "@llm011/prism-ui/react/progress"

import { cn } from "../lib/utils"

interface ProgressProps {
  value: number | null
  max?: number
  min?: number
  className?: string
  trackClassName?: string
  indicatorClassName?: string
  "aria-label"?: string
  "aria-valuetext"?: string
}

function normalizeRange(min: number, max: number, value: number | null) {
  const finiteMin = Number.isFinite(min) ? min : 0
  const finiteMax = Number.isFinite(max) ? max : 100

  // 业务上可能出现 0/0（例如没有待导入项）：单值范围按完成态展示，避免除零。
  if (finiteMax === finiteMin) {
    // 单值范围（如 0/0）在语义上视为完成；不确定值仍保持 indeterminate。
    if (value === null || !Number.isFinite(value)) {
      return { min: finiteMin, max: finiteMax, value: null, percentage: null, indeterminate: true }
    }
    return { min: finiteMin, max: finiteMax, value: finiteMax, percentage: 100, indeterminate: false }
  }

  // 异常/反转范围不要把 NaN 或非法区间传给 ARIA；回退到合法的 0–100 区间。
  const safeMin = finiteMax > finiteMin ? finiteMin : 0
  const safeMax = finiteMax > finiteMin ? finiteMax : 100

  if (value === null || !Number.isFinite(value)) {
    return {
      min: safeMin,
      max: safeMax,
      value: null,
      percentage: null,
      indeterminate: true,
    }
  }

  const clamped = Math.min(safeMax, Math.max(safeMin, value))
  const percentage = ((clamped - safeMin) / (safeMax - safeMin)) * 100
  return {
    min: safeMin,
    max: safeMax,
    value: clamped,
    percentage,
    indeterminate: false,
  }
}

function Progress({
  value,
  max = 100,
  min = 0,
  className,
  trackClassName,
  indicatorClassName,
  "aria-label": ariaLabel,
  "aria-valuetext": ariaValueText,
}: ProgressProps) {
  const normalized = normalizeRange(min, max, value)
  const defaultValueText =
    normalized.percentage === null
      ? undefined
      : `${Math.round(normalized.percentage)}%`

  return (
    <PrismProgress.Root
      value={normalized.value}
      min={normalized.min}
      max={normalized.max}
      data-slot="progress"
      data-eth-complete={normalized.percentage === 100 ? "true" : undefined}
      aria-label={ariaLabel}
      aria-valuetext={ariaValueText ?? defaultValueText}
      className={cn("eth-progress-root", className)}
    >
      <PrismProgress.Track
        data-slot="progress-track"
        className={cn("eth-progress-track", trackClassName)}
      >
        <PrismProgress.Indicator
          data-slot="progress-indicator"
          className={cn("eth-progress-indicator", indicatorClassName)}
        />
      </PrismProgress.Track>
    </PrismProgress.Root>
  )
}

export { Progress }
