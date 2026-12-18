/**
 * organizeTabs 里 rest 相关分支的集成测试。
 *
 * 判据逻辑本身在 tab-rest.spec.ts 里单测；这里钉的是**接线**：
 * 哪些 tab 真的走到了 chrome.tabs.discard、哪些被保护名单拦下、
 * 以及 restMode='off' 时自动档确实不动手。
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';

const discarded: number[] = [];

/** storage.local 的假数据。 */
let STORAGE: Record<string, unknown> = {};

/** 每个 tabId 对应的假 tab。 */
let TABS: Map<number, Record<string, unknown>> = new Map();

function makeTab(over: Record<string, unknown> & { id: number }) {
  return {
    windowId: 1,
    groupId: -1,
    active: false,
    audible: false,
    pinned: false,
    discarded: false,
    autoDiscardable: true,
    url: 'https://example.com/a',
    title: 'A',
    ...over,
  };
}

vi.mock('chrome', () => ({}));

// 在 import store 之前把全局 chrome 装好 —— 模块顶层会读 chrome.tabs。
(globalThis as unknown as { chrome: unknown }).chrome = {
  tabs: {
    get: (id: number, cb: (t: unknown) => void) => {
      const t = TABS.get(id);
      if (!t) {
        // 模拟 chrome.runtime.lastError
        (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = {
          message: `No tab with id: ${id}.`,
        };
        cb(undefined);
        return;
      }
      (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = undefined;
      cb(t);
    },
    query: (info: unknown, cb: (t: unknown[]) => void) => {
      const q = (info ?? {}) as { groupId?: number; windowId?: number };
      let all = Array.from(TABS.values());
      // windowId 也要如实过滤：Chrome 允许两个窗口各有一个同 id 的组，
      // 只按 groupId 过滤会掩盖「查太宽」的 bug。
      if (q.groupId !== undefined) all = all.filter(t => t.groupId === q.groupId);
      if (q.windowId !== undefined) all = all.filter(t => t.windowId === q.windowId);
      cb(all);
    },
    discard: (id: number, cb: (t: unknown) => void) => {
      const t = TABS.get(id);
      if (!t) {
        cb(undefined);
        return;
      }
      // 真实 Chrome 不会 discard 活跃 tab；这里如实模拟，好让测试暴露依赖它的实现。
      if (t.active) {
        cb(undefined);
        return;
      }
      discarded.push(id);
      cb({ ...t, discarded: true });
    },
    onRemoved: { addListener: () => {} },
    onCreated: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  runtime: { lastError: undefined as unknown },
  storage: {
    local: {
      // 真实代码混用两种风格：store 的 readStoredSessions/persist 走回调，
      // tab-open-times 走 Promise。两种都要支持，否则 ensureLoaded 永不 resolve。
      get: (key: unknown, cb?: (result: Record<string, unknown>) => void) => {
        const keys = Array.isArray(key) ? key : [key];
        const result: Record<string, unknown> = {};
        for (const k of keys) if (String(k) in STORAGE) result[String(k)] = STORAGE[String(k)];
        if (typeof cb === 'function') { cb(result); return; }
        return Promise.resolve(result);
      },
      set: (items: Record<string, unknown>, cb?: () => void) => {
        Object.assign(STORAGE, items);
        if (typeof cb === 'function') { cb(); return; }
        return Promise.resolve();
      },
    },
  },
  tabGroups: { query: (_f: unknown, cb: (g: unknown[]) => void) => cb([]) },
  debugger: { onDetach: { addListener: () => {} } },
};

// 每个用例都用一个全新的 store 实例（避免单例状态串味）
async function freshStore() {
  const mod = await import('./store');
  return new mod.BrowserSessionStore();
}

/** 造一个 session 占住 groupId，供 liveSessionTabIds 使用。 */
function seedSession(store: unknown, groupId: number, windowId = 1) {
  // sessions 是 protected，测试里只能绕过类型访问。
  (store as { sessions: Map<string, unknown> }).sessions.set('s1', {
    sessionId: 's1',
    groupId,
    windowId,
    createdAt: Date.now(),
    updatedAt: Date.now(),
  });
}

const YESTERDAY = Date.now() - 26 * 60 * 60 * 1000;

beforeEach(() => {
  discarded.length = 0;
  TABS = new Map();
  STORAGE = {};
});

describe('organizeTabs rest 分支', () => {
  it('显式 rest 会 discard 这些 tab', async () => {
    TABS.set(10, makeTab({ id: 10 }));
    TABS.set(11, makeTab({ id: 11 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest', tabs: [10, 11] }],
    });

    expect(discarded.sort()).toEqual([10, 11]);
    expect(out.applied.rest.rested.sort()).toEqual([10, 11]);
    expect(out.applied.rest.restSkipped).toEqual([]);
  });

  it('活跃 tab 即使被显式点名也不 discard（Chrome 也不会让你 discard）', async () => {
    TABS.set(10, makeTab({ id: 10, active: true }));
    TABS.set(11, makeTab({ id: 11 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest', tabs: [10, 11] }],
    });

    expect(discarded).toEqual([11]);
    expect(out.applied.rest.restSkipped).toEqual([
      { tabId: 10, reason: '是当前正在看的标签' },
    ]);
  });

  it('出声的、固定的 tab 不动', async () => {
    TABS.set(10, makeTab({ id: 10, audible: true }));
    TABS.set(11, makeTab({ id: 11, pinned: true }));
    TABS.set(12, makeTab({ id: 12 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest', tabs: [10, 11, 12] }],
    });

    expect(discarded).toEqual([12]);
    // 按 tabId 比而不是按 reason 字符串排序：中文的 locale 排序结果和字面量
    // 顺序不一致，用 code point 排出来的次序跟写在这里的两行对不上。
    expect(out.applied.rest.restSkipped).toEqual([
      { tabId: 10, reason: '正在播放声音' },
      { tabId: 11, reason: '已被固定' },
    ]);
  });

  it('正被 session 占用的 tab 不动（会打断正在跑的流程）', async () => {
    TABS.set(10, makeTab({ id: 10, groupId: 5 }));
    TABS.set(11, makeTab({ id: 11, groupId: -1 }));
    const store = await freshStore();
    seedSession(store, 5);

    const out = await store.organizeTabs({
      ops: [{ op: 'rest', tabs: [10, 11] }],
    });

    expect(discarded).toEqual([11]);
    expect(out.applied.rest.restSkipped).toEqual([
      { tabId: 10, reason: '正被 Ethan 会话或调试器使用' },
    ]);
  });

  it('不存在的 tab 记进 restFailed', async () => {
    TABS.set(11, makeTab({ id: 11 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest', tabs: [999, 11] }],
    });

    expect(discarded).toEqual([11]);
    expect(out.applied.rest.restFailed).toHaveLength(1);
    expect(out.applied.rest.restFailed[0].tabId).toBe(999);
  });
});

describe('rest_auto 与开关', () => {
  it('restMode=off 时自动档一个都不动，并说明原因', async () => {
    TABS.set(10, makeTab({ id: 10, groupId: 5 }));
    TABS.set(11, makeTab({ id: 11, groupId: 5 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest_auto', groupId: 5 }],
      restMode: 'off',
    });

    expect(discarded).toEqual([]);
    expect(out.applied.rest.restSkipped).toHaveLength(2);
  });

  it('rest_group 是显式指令，不受 restMode=off 影响', async () => {
    TABS.set(10, makeTab({ id: 10, groupId: 5 }));
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest_group', groupId: 5 }],
      restMode: 'off',
    });

    expect(discarded).toEqual([10]);
    expect(out.applied.rest.rested).toEqual([10]);
  });

  it('rest_auto 在组已不存在时不做任何事', async () => {
    const store = await freshStore();
    const out = await store.organizeTabs({
      ops: [{ op: 'rest_auto', groupId: 77 }],
    });
    expect(discarded).toEqual([]);
    expect(out.applied.rest.rested).toEqual([]);
  });
});

describe('自动档的时间判据必须有据可依', () => {
  it('没有打开时间记录时不动手，也不用 lastAccessed 兜底', async () => {
    // lastAccessed 是「最近访问」且对后台 tab 长时间不刷新，比真实打开时间旧。
    // 拿它兜底会把「昨天开的、正在填表的 tab」判成昨天而 discard，草稿就没了。
    TABS.set(
      10,
      makeTab({
        id: 10,
        groupId: 5,
        lastAccessed: Date.now() - 30 * 24 * 60 * 60 * 1000,
      }),
    );
    const store = await freshStore();

    const out = await store.organizeTabs({
      ops: [{ op: 'rest_auto', groupId: 5 }],
    });

    expect(discarded).toEqual([]);
    expect(out.applied.rest.restSkipped).toEqual([
      { tabId: 10, reason: '是今天打开的，先不处理' },
    ]);
  });

  it('显式 rest 不受「没有记录」影响，照样动手', async () => {
    TABS.set(10, makeTab({ id: 10, lastAccessed: Date.now() }));
    const store = await freshStore();

    const out = await store.organizeTabs({ ops: [{ op: 'rest', tabs: [10] }] });

    expect(discarded).toEqual([10]);
    expect(out.applied.rest.rested).toEqual([10]);
  });
});

describe('liveSessionTabIds 按 (groupId, windowId) 定位', () => {
  it('另一个窗口里的同 id 组不算被 session 占用', async () => {
    // Chrome 允许两个窗口各有一个同 id 的组。session 在 window 1/group 5，
    // window 2 的 group 5 是用户的普通组 —— 只按 groupId 查会把它一起保护掉，
    // 那个组就永远休息不了。
    TABS.set(10, makeTab({ id: 10, groupId: 5, windowId: 1 })); // session 组
    TABS.set(11, makeTab({ id: 11, groupId: 5, windowId: 2 })); // 用户自己的组
    const store = await freshStore();
    seedSession(store, 5, /* windowId */ 1);

    const out = await store.organizeTabs({
      ops: [{ op: 'rest_group', groupId: 5 }],
    });

    // 11 属于另一个窗口的组；它不在 session 里，不该被保护。
    expect(out.applied.rest.rested).toEqual([11]);
    expect(discarded).toEqual([11]);
    expect(out.applied.rest.restSkipped).toEqual([
      { tabId: 10, reason: '正被 Ethan 会话或调试器使用' },
    ]);
  });
});

describe('定时自动休息（autoRestIdleTabs）', () => {
  it('只休息昨天及更早打开的普通 tab，今天打开的/受保护的都不动', async () => {
    const { recordTabOpened, flushOpenTimes } = await import('./tab-open-times');
    TABS.set(10, makeTab({ id: 10, windowId: 1 }));
    TABS.set(11, makeTab({ id: 11, windowId: 1 }));
    TABS.set(12, makeTab({ id: 12, windowId: 1, active: true }));
    TABS.set(13, makeTab({ id: 13, windowId: 1, audible: true }));
    TABS.set(14, makeTab({ id: 14, windowId: 1, pinned: true }));
    TABS.set(15, makeTab({ id: 15, windowId: 1, url: 'chrome://settings' }));
    TABS.set(16, makeTab({ id: 16, windowId: 1, url: 'http://localhost:3000' }));
    await recordTabOpened(10, YESTERDAY);
    await recordTabOpened(11, Date.now());
    await recordTabOpened(12, YESTERDAY);
    await recordTabOpened(13, YESTERDAY);
    await recordTabOpened(14, YESTERDAY);
    await recordTabOpened(15, YESTERDAY);
    await recordTabOpened(16, YESTERDAY);
    await flushOpenTimes();
    const store = await freshStore();

    const rest = await store.autoRestIdleTabs();

    expect(discarded).toEqual([10]);
    expect(rest.rested).toEqual([10]);
    const skipped = new Map(rest.restSkipped.map(x => [x.tabId, x.reason]));
    expect(skipped.get(11)).toBe('是今天打开的，先不处理');
    expect(skipped.get(12)).toBe('是当前正在看的标签');
    expect(skipped.get(13)).toBe('正在播放声音');
    expect(skipped.get(14)).toBe('已被固定');
    expect(skipped.get(15)).toBe('受保护的页面（内部页/本地文件/本地服务）');
    expect(skipped.get(16)).toBe('受保护的页面（内部页/本地文件/本地服务）');
  });

  it('没有打开时间记录的 tab 视为今天，不动手', async () => {
    TABS.set(20, makeTab({ id: 20 }));
    const store = await freshStore();

    const rest = await store.autoRestIdleTabs();

    expect(discarded).toEqual([]);
    expect(rest.restSkipped).toEqual([
      { tabId: 20, reason: '是今天打开的，先不处理' },
    ]);
  });

  it('正被 session 占用的 tab 不动', async () => {
    const { recordTabOpened, flushOpenTimes } = await import('./tab-open-times');
    TABS.set(30, makeTab({ id: 30, groupId: 5 }));
    TABS.set(31, makeTab({ id: 31, groupId: -1 }));
    await recordTabOpened(30, YESTERDAY);
    await recordTabOpened(31, YESTERDAY);
    await flushOpenTimes();
    const store = await freshStore();
    seedSession(store, 5);

    const rest = await store.autoRestIdleTabs();

    expect(discarded).toEqual([31]);
    expect(rest.restSkipped).toEqual([
      { tabId: 30, reason: '正被 Ethan 会话或调试器使用' },
    ]);
  });
});
