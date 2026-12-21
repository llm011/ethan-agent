/**
 * 「已关闭的 tab」/「浏览历史」与当前已打开 tab 的合并、去重。
 *
 * 两个历史数据源：
 *   - `chrome.sessions.getRecentlyClosed()`：最近关闭的 tab/窗口（最多 25 条），
 *     带关闭时间；
 *   - `chrome.history.search()`：浏览过的 URL（含没开成 tab 的页面），带最近访问
 *     时间；需要 manifest 的 `history` 权限。
 *
 * 去重优先级：还开着的 tab > 已关闭的 tab > 浏览历史；按 URL 归一（忽略 hash，
 * 根路径末尾斜杠）去重，同一类历史里同 URL 只留最近一次。
 *
 * 本模块是纯函数（不碰 chrome API），方便单测。
 */
import { clampLimit, collectTabMatches } from './tab-search';
import type {
  BrowserSessionTab,
  BrowserTabSearchMatch,
  BrowserTabSearchParams,
} from '../../shared';

/** 一条已关闭的 tab —— 在 BrowserSessionTab 基础上带上关闭时间。 */
export interface ClosedTabEntry {
  tab: BrowserSessionTab;
  /** 关闭时间（毫秒时间戳）。来源见 normalizeClosedAt 对 lastModified 单位的处理。 */
  closedAt: number;
}

/** 一条浏览历史 —— 带上最近访问时间。 */
export interface HistoryTabEntry {
  tab: BrowserSessionTab;
  /** 最近访问时间（毫秒时间戳）。 */
  visitedAt: number;
}

/** `chrome.history.HistoryItem` 里我们真正用到的部分（放宽类型便于单测构造）。 */
export interface RawHistoryItem {
  url?: string;
  title?: string;
  lastVisitTime?: number;
}

/**
 * 把 `sessions.Session.lastModified` 归一成**毫秒**时间戳。
 *
 * 这个字段的单位有分歧：Chrome 官方文档写的是「seconds since the epoch」，
 * 而 `@types/chrome` 的类型注释写的是 milliseconds。猜错一边的后果是「只搜今天」
 * 直接失效（按秒当毫秒会算成 1970 年，一条都留不下；按毫秒当秒会溢出到遥远的未来，
 * 昨天的也全算今天）——而且不会报错，只是搜不到历史，很难发现。
 *
 * 所以这里不赌单位，用量级判断：当前时间戳在秒级约 1.7e9、毫秒级约 1.7e12。
 * 1e11 这个分界落在两者之间且远离任何一边，足以区分。
 */
export function normalizeClosedAt(lastModified: number | undefined): number {
  if (typeof lastModified !== 'number' || !Number.isFinite(lastModified) || lastModified <= 0) {
    return 0;
  }
  return lastModified < 1e11 ? lastModified * 1000 : lastModified;
}

/**
 * 已关闭的 tab 转成 BrowserSessionTab。
 *
 * **不能复用 `toSessionTab`**：它走 `getTabId`，而 `id` 缺失时直接 throw。
 * `sessions` 返回的是**已经不存在的** tab，`id` 基本取不到（`windowId`/`groupId`
 * 同样没有意义），用 `toSessionTab` 会在第一条就抛 —— 而调用方的 catch 会把它
 * 降级成空数组，表现是「开关点了完全没反应」，且没有任何线索。所以这里自己构造：
 * id 缺失时用负数序号兜底，只保证「有个唯一键」+「URL/标题可搜可点」。
 */
export function closedToSessionTab(
  tab: { id?: number; windowId?: number; url?: string; title?: string; favIconUrl?: string },
  fallbackId: number,
): BrowserSessionTab {
  return {
    tabId: typeof tab.id === 'number' ? tab.id : fallbackId,
    windowId: typeof tab.windowId === 'number' ? tab.windowId : -1,
    url: tab.url,
    title: tab.title,
    ...(tab.favIconUrl ? { favIconUrl: tab.favIconUrl } : {}),
  };
}

/** `sessions.Session` 里我们真正用到的部分（故意放宽类型，便于单测构造）。 */
export interface RawSession {
  lastModified?: number;
  tab?: { id?: number; windowId?: number; url?: string; title?: string; favIconUrl?: string };
  window?: {
    tabs?: { id?: number; windowId?: number; url?: string; title?: string; favIconUrl?: string }[];
  };
}

/**
 * 把 sessions 返回的 Session 摊平成「已关闭的 tab」条目，带上关闭时间。
 *
 * 关闭整个窗口时窗口里的 tab 会一并带出来，这里逐个展开。
 */
export function toClosedEntries(sessions: RawSession[]): ClosedTabEntry[] {
  const out: ClosedTabEntry[] = [];
  let seq = 0;
  for (const s of sessions) {
    const closedAt = normalizeClosedAt(s.lastModified);
    if (s.tab) {
      out.push({ tab: closedToSessionTab(s.tab, -(++seq)), closedAt });
    }
    for (const t of s.window?.tabs ?? []) {
      out.push({ tab: closedToSessionTab(t, -(++seq)), closedAt });
    }
  }
  return out;
}

/**
 * 浏览历史条目转成 PaletteMatch 可用的 HistoryTabEntry。
 *
 * 和已关闭的 tab 一样，历史项没有活着的 tab id：用负数区间（-1000000 起）兜底，
 * 与已关闭条目的 -1..-N 区分开，只求唯一键 + URL/标题可搜可点。
 */
export function toHistoryEntries(items: RawHistoryItem[]): HistoryTabEntry[] {
  const out: HistoryTabEntry[] = [];
  let seq = 0;
  for (const item of items) {
    if (!item || typeof item.url !== 'string' || !item.url) continue;
    const visitedAt = normalizeClosedAt(item.lastVisitTime);
    out.push({
      tab: {
        tabId: -1_000_000 - ++seq,
        windowId: -1,
        url: item.url,
        title: item.title,
      },
      visitedAt,
    });
  }
  return out;
}

/**
 * 浏览历史的去重键：在 dedupeKey 基础上再忽略 query。
 *
 * 历史里同一个页面常因 query 参数不同（分页、tab、追踪参数）出现很多条，
 * 面板又只展示 host 和标题，看起来就是一堆重复项。按「origin + pathname」
 * 收拢，只保留最近访问的那一条。
 */
export function historyDedupeKey(url: string | undefined): string {
  if (!url) return '';
  try {
    const u = new URL(url);
    u.hash = '';
    u.search = '';
    let s = u.toString();
    if (s.endsWith('/') && u.pathname === '/') s = s.slice(0, -1);
    return s;
  } catch {
    return url;
  }
}

/** 把 URL 归一化成去重键：忽略 hash，去掉末尾斜杠差异。 */
export function dedupeKey(url: string | undefined): string {
  if (!url) return '';
  try {
    const u = new URL(url);
    u.hash = '';
    // 末尾斜杠：https://a.com/ 与 https://a.com 视为同一页
    let s = u.toString();
    if (s.endsWith('/') && u.pathname === '/') s = s.slice(0, -1);
    return s;
  } catch {
    // 非标准 URL（chrome://、about: 等）原样比对
    return url;
  }
}

/**
 * 去掉「当前还开着」的已关闭条目。
 *
 * 按 URL 去重（忽略 hash）：同一个 URL 只要现在还开在任意一个 tab 里，
 * 就不该出现在「已关闭」结果里——用户要的是「刚才关掉了、现在能找回来的」。
 */
export function excludeOpenTabs(
  closed: ClosedTabEntry[],
  openTabs: BrowserSessionTab[],
): ClosedTabEntry[] {
  const open = new Set<string>();
  for (const t of openTabs) {
    const k = dedupeKey(t.url);
    if (k) open.add(k);
  }
  const seen = new Set<string>();
  const out: ClosedTabEntry[] = [];
  for (const c of closed) {
    const k = dedupeKey(c.tab.url);
    if (!k) continue;
    if (open.has(k)) continue;
    // 同一条历史也可能重复出现（同 URL 关了又关），只留最近一次
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(c);
  }
  return out;
}

/**
 * 去掉「已开着 / 已关闭」里已出现过的历史条目，并在历史内部按 URL 去重。
 *
 * 历史里同一个 URL 可能访问过很多次，只保留最近一次（visitedAt 最大）。传入的
 * 顺序不保证按时间排，所以先按 visitedAt 降序再收。
 */
export function excludeHistoryEntries(
  history: HistoryTabEntry[],
  seenUrls: Iterable<string>,
): HistoryTabEntry[] {
  const seen = new Set<string>();
  for (const url of seenUrls) {
    const k = historyDedupeKey(url);
    if (k) seen.add(k);
  }
  const sorted = [...history].sort((a, b) => b.visitedAt - a.visitedAt);
  const out: HistoryTabEntry[] = [];
  for (const h of sorted) {
    const k = historyDedupeKey(h.tab.url);
    if (!k) continue;
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(h);
  }
  return out;
}

/** 只保留「今天」关闭的条目（本地时区）。 */
export function filterToday(
  closed: ClosedTabEntry[],
  now: number = Date.now(),
): ClosedTabEntry[] {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  const startMs = start.getTime();
  return closed.filter(c => c.closedAt >= startMs);
}

/** 合并搜索结果里的一条，附上来源标记。 */
export interface MergedMatch extends BrowserTabSearchMatch {
  /** 'open' = 当前还开着；'closed' = 最近关闭；'history' = 浏览历史。 */
  source: 'open' | 'closed' | 'history';
  /** 仅 closed：关闭时间（毫秒）。 */
  closedAt?: number;
  /** 仅 history：最近访问时间（毫秒）。 */
  visitedAt?: number;
}

export interface MergedSearchResult {
  query: string;
  total: number;
  scanned: number;
  truncated: boolean;
  matches: MergedMatch[];
}

/** 一条候选的「最近使用时间」：开着看最近激活，关闭看关闭时间，历史看访问时间。 */
function recencyOf(match: MergedMatch): number {
  if (match.source === 'closed') return match.closedAt ?? 0;
  if (match.source === 'history') return match.visitedAt ?? 0;
  // lastAccessed 是最近激活时间；拿不到时退回账本里的打开时间，再不行按 0 垫底
  return match.tab.lastAccessed ?? match.tab.openedAt ?? 0;
}

/**
 * 在「当前已打开的 tab」+（可选）「今天关闭的 tab」里搜索。
 *
 * includeClosed 打开时才查历史；两批结果各自排序后按分数归并，
 * 保证「还开着的」和「关掉的」混合时仍然按相关度排，而不是先一堆开着的、
 * 再一堆关掉的。同分时**开着的优先**——用户多半想找还开着的那个。
 */
export function searchTabsWithHistory(
  openTabs: BrowserSessionTab[],
  closedTabs: ClosedTabEntry[],
  params: BrowserTabSearchParams,
  groups: Map<number, { title?: string; color?: string }> = new Map(),
  now: number = Date.now(),
  historyTabs: HistoryTabEntry[] = [],
): MergedSearchResult {
  const limit = clampLimit(params.limit);
  const openResult = collectTabMatches(openTabs, params, groups);

  if (!params.includeClosed) {
    const openMatches: MergedMatch[] = openResult.matches.map(m => ({
      ...m,
      source: 'open' as const,
    }));
    openMatches.sort((a, b) => compareMerged(a, b));
    const matches = openMatches.slice(0, limit);
    return {
      query: openResult.query,
      total: openResult.matches.length,
      scanned: openResult.scanned,
      truncated: openMatches.length > matches.length,
      matches,
    };
  }

  // 历史只取今天关闭的，且不与当前开着的重复
  const candidates = filterToday(excludeOpenTabs(closedTabs, openTabs), now);
  const closedTabsOnly = candidates.map(c => c.tab);
  const closedResult = collectTabMatches(closedTabsOnly, params, groups);

  // 浏览历史：去掉已开着和今天已关闭里出现过的 URL（历史优先级最低），
  // 历史内部同 URL 只留最近一次。
  const seenUrls: string[] = [];
  for (const t of openTabs) if (t.url) seenUrls.push(t.url);
  for (const c of candidates) if (c.tab.url) seenUrls.push(c.tab.url);
  const historyCandidates = excludeHistoryEntries(historyTabs, seenUrls);
  const historyResult = collectTabMatches(historyCandidates.map(h => h.tab), params, groups);

  // 用 URL 回填关闭/访问时间（searchTabs 的返回里没有这些字段）
  const closedAtByKey = new Map<string, number>();
  for (const c of candidates) {
    const k = dedupeKey(c.tab.url);
    if (k && !closedAtByKey.has(k)) closedAtByKey.set(k, c.closedAt);
  }
  const visitedAtByKey = new Map<string, number>();
  for (const h of historyCandidates) {
    const k = dedupeKey(h.tab.url);
    if (k && !visitedAtByKey.has(k)) visitedAtByKey.set(k, h.visitedAt);
  }

  const merged: MergedMatch[] = [
    ...openResult.matches.map(m => ({ ...m, source: 'open' as const })),
    ...closedResult.matches.map(m => {
      const k = dedupeKey(m.tab.url);
      const at = closedAtByKey.get(k);
      return {
        ...m,
        source: 'closed' as const,
        ...(typeof at === 'number' ? { closedAt: at } : {}),
      };
    }),
    ...historyResult.matches.map(m => {
      const k = dedupeKey(m.tab.url);
      const at = visitedAtByKey.get(k);
      return {
        ...m,
        source: 'history' as const,
        ...(typeof at === 'number' ? { visitedAt: at } : {}),
      };
    }),
  ];

  // 命令面板的排序口径：**按最近使用时间倒序**（刚用过的排最上面）。
  // 时间相同再按相关度（命中词数 → 分数）→ 还开着的优先 → tabId 稳定排序。
  merged.sort((a, b) => compareMerged(a, b));

  // 截断在**合并之后**按同一个 limit 做。
  // 不能沿用三批各自的 matches 长度：那样等于把上限翻倍（各留 limit 条），
  // 面板会一次列出 3×limit 行，而面板要限高滚动。
  const matches = merged.slice(0, limit);

  return {
    query: openResult.query,
    total: openResult.matches.length + closedResult.matches.length + historyResult.matches.length,
    scanned: openResult.scanned + closedResult.scanned + historyResult.scanned,
    // 只看合并后的总数够不够撑满 limit，各批自己的 truncated 在这里没有意义
    truncated: merged.length > matches.length,
    matches,
  };
}

function sourceRank(source: MergedMatch['source']): number {
  return source === 'open' ? 0 : source === 'closed' ? 1 : 2;
}

function compareMerged(a: MergedMatch, b: MergedMatch): number {
  // 先按来源分段：还开着的 > 今天已关闭 > 浏览历史。
  // 浏览历史永远垫底，不会因为访问时间更近而跑到前面。
  const ra = sourceRank(a.source);
  const rb = sourceRank(b.source);
  if (ra !== rb) return ra - rb;
  // 同来源内按最近使用时间倒序（开着看最近激活，关闭看关闭时间，历史看访问时间）
  const ta = recencyOf(a);
  const tb = recencyOf(b);
  if (tb !== ta) return tb - ta;
  const ka = a.matchedKeywords.length;
  const kb = b.matchedKeywords.length;
  if (kb !== ka) return kb - ka;
  if (b.score !== a.score) return b.score - a.score;
  return a.tab.tabId - b.tab.tabId;
}
