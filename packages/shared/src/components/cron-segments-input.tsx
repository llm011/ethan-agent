"use client";

import { Plus, Trash2 } from "lucide-react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { validateCronSegments } from "../lib/cron";

export interface CronSegmentsInputProps {
  value: string[];
  onChange: (next: string[]) => void;
  /** 第一个输入框的 aria-label；后续输入框自动加序号，现有测试依赖默认值。 */
  firstAriaLabel?: string;
  placeholder?: string;
  onEnter?: () => void;
}

/**
 * 多时间段 cron 输入：每行一个 5 段表达式，右侧删除；下方「+」新增时间段。
 * 多个表达式取并集触发（如白天每 5 分钟、晚上每小时）。
 */
export function CronSegmentsInput({
  value,
  onChange,
  firstAriaLabel = "定时规则",
  placeholder = "0 9 * * *",
  onEnter,
}: CronSegmentsInputProps) {
  const segments = value.length > 0 ? value : [""];
  const validation = validateCronSegments(segments);

  const update = (index: number, next: string) => {
    onChange(segments.map((item, i) => (i === index ? next : item)));
  };

  const remove = (index: number) => {
    onChange(segments.filter((_, i) => i !== index));
  };

  return (
    <div className="space-y-1.5">
      {segments.map((segment, index) => {
        const patternError = validation.errors[index];
        return (
          <div key={index} className="space-y-1">
            <div className="flex items-center gap-1.5">
              <Input
                aria-label={index === 0 ? firstAriaLabel : `${firstAriaLabel} ${index + 1}`}
                value={segment}
                onChange={(e) => update(index, e.target.value)}
                placeholder={placeholder}
                className="font-mono"
                aria-invalid={!!patternError}
                onKeyDown={(e) => e.key === "Enter" && onEnter?.()}
              />
              {segments.length > 1 && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`删除时间段 ${index + 1}`}
                  title="删除这个时间段"
                  onClick={() => remove(index)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              )}
            </div>
            {patternError && (
              <p className="text-xs text-destructive">
                时间段 {index + 1}：{patternError}
              </p>
            )}
          </div>
        );
      })}
      {validation.overlaps.length > 0 && (
        <div role="alert" className="space-y-0.5 text-xs text-destructive">
          {validation.overlaps.map((overlap) => (
            <p key={`${overlap.a}-${overlap.b}`}>{overlap.message}</p>
          ))}
        </div>
      )}
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-label="添加时间段"
        onClick={() => onChange([...segments, ""])}
      >
        <Plus className="h-3.5 w-3.5" />
        添加时间段
      </Button>
    </div>
  );
}
