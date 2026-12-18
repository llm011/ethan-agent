/** 多时间段 cron 的纯函数工具（Web 与 Desktop 共用）。 */

/**
 * 把 cron 字符串或数组拆成去空白的段列表。
 * 支持旧字段的单段字符串、以换行（\n）或分号（;）分隔的多段字符串，以及字符串数组。
 */
export function splitCronInput(value: string | string[] | null | undefined): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => String(item ?? "").trim()).filter(Boolean);
  }
  return String(value ?? "")
    .split(/[\n;]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** 把多段 cron 合并成接口使用的字符串（换行分隔，单段时与原值一致）。 */
export function joinCronSegments(segments: string[]): string {
  return segments.map((item) => item.trim()).filter(Boolean).join("\n");
}
