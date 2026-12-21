/* eslint-disable */
// 页面指令结果的会话级缓存（chrome.storage.session）。
//
// 为什么要缓存：问本页首轮会输出结构化摘要，重新点一次要再调一次模型、再等十几秒。
// 同一标签页（同一 URL）在**本次浏览器会话**内重复点击应直接复用上次结果。
//
// 为什么用 storage.session 而不是 local：摘要只在本次浏览器会话内有意义，关掉浏览器
// 自动清空，避免陈旧内容跨天残留；也不需要额外的清理逻辑。
//
// 键 = commandId + URL：同一页面不同指令互不串；刷新页面/换页面 URL 变了自然不命中。
// 页面内容在同 URL 下变化（如 SPA 局部更新）由面板里的「刷新」按钮显式绕过并覆盖缓存。
//
// 纯逻辑（key / 读取 / 淘汰）单独导出，便于单测；storage 读写只在这里封装。

export const RESULT_CACHE_STORAGE_KEY = 'resultCacheV1';
export const RESULT_CACHE_MAX_ENTRIES = 50;

export interface CachedCommandResult {
  commandId: string;
  url: string;
  title: string;
  markdown: string;
  sessionId: string;
  updatedAt: number;
}

export type ResultCacheMap = Record<string, CachedCommandResult>;

export function resultCacheKey(commandId: string, url: string): string {
  return commandId + '::' + url;
}

/** 从缓存表里取一条有效结果；不存在或内容为空都算未命中。 */
export function getResultCache(
  map: ResultCacheMap | undefined | null,
  commandId: string,
  url: string,
): CachedCommandResult | null {
  if (!map) return null;
  const hit = map[resultCacheKey(commandId, url)];
  if (!hit || typeof hit.markdown !== 'string' || !hit.markdown) return null;
  return hit;
}

/**
 * 写入一条缓存并返回新表（不修改入参）。
 * 超出上限时按 updatedAt 淘汰最旧的条目。
 */
export function putResultCache(
  map: ResultCacheMap | undefined | null,
  entry: CachedCommandResult,
  maxEntries: number = RESULT_CACHE_MAX_ENTRIES,
): ResultCacheMap {
  const next: ResultCacheMap = { ...(map || {}) };
  next[resultCacheKey(entry.commandId, entry.url)] = entry;
  const keys = Object.keys(next);
  if (keys.length > maxEntries) {
    keys
      .sort((a, b) => (next[a]!.updatedAt || 0) - (next[b]!.updatedAt || 0))
      .slice(0, keys.length - maxEntries)
      .forEach(k => delete next[k]);
  }
  return next;
}

/** 从 storage.session 读缓存表；失败按空表处理。 */
async function readMap(): Promise<ResultCacheMap> {
  try {
    const stored = await chrome.storage.session.get(RESULT_CACHE_STORAGE_KEY);
    const value = stored[RESULT_CACHE_STORAGE_KEY];
    if (value && typeof value === 'object') return value as ResultCacheMap;
  } catch {
    /* 忽略：缓存不可用就当未命中 */
  }
  return {};
}

/** 读取某指令在某 URL 上的缓存结果；未命中返回 null。 */
export async function getCachedCommandResult(
  commandId: string,
  url: string,
): Promise<CachedCommandResult | null> {
  return getResultCache(await readMap(), commandId, url);
}

/** 写入/覆盖某条缓存结果。 */
export async function setCachedCommandResult(entry: CachedCommandResult): Promise<void> {
  try {
    const map = await readMap();
    const next = putResultCache(map, entry);
    await chrome.storage.session.set({ [RESULT_CACHE_STORAGE_KEY]: next });
  } catch {
    /* 缓存写失败不影响正常结果展示 */
  }
}

/** 清空全部指令结果缓存（供测试或后续设置项使用）。 */
export async function clearCommandResultCache(): Promise<void> {
  try {
    await chrome.storage.session.remove(RESULT_CACHE_STORAGE_KEY);
  } catch {
    /* 忽略 */
  }
}
