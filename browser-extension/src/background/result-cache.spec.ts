import { describe, expect, it } from 'vitest';
import {
  getResultCache,
  putResultCache,
  resultCacheKey,
  type CachedCommandResult,
} from './result-cache';

const make = (commandId: string, url: string, at: number, markdown = '摘要'): CachedCommandResult => ({
  commandId, url, title: '问本页', markdown, sessionId: 'cmd-1', updatedAt: at,
});

describe('指令结果会话缓存（纯逻辑）', () => {
  it('按 commandId + URL 作为键，互不串', () => {
    const map = putResultCache({}, make('ask-page', 'https://a.com/1', 100));
    expect(getResultCache(map, 'ask-page', 'https://a.com/1')?.markdown).toBe('摘要');
    expect(getResultCache(map, 'ask-page', 'https://a.com/2')).toBeNull();
    expect(getResultCache(map, 'other', 'https://a.com/1')).toBeNull();
    expect(resultCacheKey('ask-page', 'https://a.com/1')).toBe('ask-page::https://a.com/1');
  });

  it('同一键再次写入会覆盖旧结果', () => {
    let map = putResultCache({}, make('ask-page', 'https://a.com/1', 100, '旧'));
    map = putResultCache(map, make('ask-page', 'https://a.com/1', 200, '新'));
    expect(getResultCache(map, 'ask-page', 'https://a.com/1')?.markdown).toBe('新');
    expect(Object.keys(map)).toHaveLength(1);
  });

  it('空内容不算命中（生成失败/取消不缓存）', () => {
    const map = putResultCache({}, make('ask-page', 'https://a.com/1', 100, ''));
    expect(getResultCache(map, 'ask-page', 'https://a.com/1')).toBeNull();
  });

  it('超过上限时淘汰最旧条目', () => {
    let map = {};
    for (let i = 0; i < 5; i++) {
      map = putResultCache(map, make('ask-page', 'https://a.com/' + i, i + 1), 3);
    }
    const keys = Object.keys(map).sort();
    expect(keys).toEqual([
      'ask-page::https://a.com/2',
      'ask-page::https://a.com/3',
      'ask-page::https://a.com/4',
    ]);
  });

  it('写入不修改原表（避免并发读改写互相污染）', () => {
    const original = putResultCache({}, make('ask-page', 'https://a.com/1', 100));
    const before = JSON.stringify(original);
    putResultCache(original, make('ask-page', 'https://a.com/2', 200));
    expect(JSON.stringify(original)).toBe(before);
  });
});
