import { describe, expect, it } from 'vitest';
import { formatOpenDuration } from './open-duration';

const NOW = new Date('2026-09-24T15:00:00').getTime();
const ago = (ms: number) => NOW - ms;

describe('formatOpenDuration', () => {
  it('缺失或非法时间不显示', () => {
    expect(formatOpenDuration(undefined, NOW)).toBe('');
    expect(formatOpenDuration(0, NOW)).toBe('');
    expect(formatOpenDuration(Number.NaN, NOW)).toBe('');
    expect(formatOpenDuration(-1, NOW)).toBe('');
  });

  it('不到 1 分钟显示刚刚打开', () => {
    expect(formatOpenDuration(ago(0), NOW)).toBe('刚刚打开');
    expect(formatOpenDuration(ago(59_999), NOW)).toBe('刚刚打开');
  });

  it('分钟级', () => {
    expect(formatOpenDuration(ago(60_000), NOW)).toBe('打开 1 分钟');
    expect(formatOpenDuration(ago(59 * 60_000), NOW)).toBe('打开 59 分钟');
  });

  it('小时级', () => {
    expect(formatOpenDuration(ago(60 * 60_000), NOW)).toBe('打开 1 小时');
    expect(formatOpenDuration(ago(23 * 3600_000), NOW)).toBe('打开 23 小时');
  });

  it('天级', () => {
    expect(formatOpenDuration(ago(24 * 3600_000), NOW)).toBe('打开 1 天');
    expect(formatOpenDuration(ago(72 * 3600_000), NOW)).toBe('打开 3 天');
  });

  it('时钟回拨（打开时间晚于现在）按刚刚打开处理', () => {
    expect(formatOpenDuration(NOW + 10_000, NOW)).toBe('刚刚打开');
  });
});
