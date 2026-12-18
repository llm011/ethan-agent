/**
 * 把 tab 打开时间格式化成「打开了多久」的展示文案。
 *
 * 纯函数、可单测；content script 编译成经典脚本不能 import，靠构建时内联
 * （见 content/tab-palette.ts 的 `@inline` 标记与 vite.config.ts）。
 */
export function formatOpenDuration(
  openedAt: number | undefined,
  now: number = Date.now(),
): string {
  if (typeof openedAt !== 'number' || !Number.isFinite(openedAt) || openedAt <= 0) {
    return '';
  }
  // 时钟回拨时不要让「打开时长」变成负数
  const elapsed = Math.max(0, now - openedAt);
  const minutes = Math.floor(elapsed / 60_000);
  if (minutes < 1) return '刚刚打开';
  if (minutes < 60) return `打开 ${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `打开 ${hours} 小时`;
  const days = Math.floor(hours / 24);
  return `打开 ${days} 天`;
}
