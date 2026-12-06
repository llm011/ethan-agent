/**
 * session create 的自检与回滚测试。
 *
 * 钉的是用户遇到的 bug：让 Ethan 操作浏览器时，「一句话」开了 3 个 tab。
 * 真实链路（sessions.db 里的调用记录）是 createSession 每次都：
 *   建 tab → tabs.group → reconcile（tabs.query({groupId})）→ 拿到空数组
 *   → 抛 Session not found，而建出来的 tab/group 留在原地没回滚。
 * 模型看到 not found 以为没建成，换参数重试两次 → 三个孤儿 tab。
 *
 * 这里钉两条：
 *   1) 打完组后 tabs.query 第一次为空（模拟 tabGroups 索引延迟），
 *      重查一次能拿到 tab，create 应成功，不报错；
 *   2) 重查仍为空时，create 抛错前必须把刚建的 tab 关掉，不留孤儿。
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';

let TABS: Map<number, Record<string, unknown>> = new Map();
let NEXT_ID = 100;
const created: Array<Record<string, unknown>> = [];
const removed: number[] = [];
const ungrouped: number[] = [];
/** 让 tabs.query 在打完组后「延迟落库」：前 N 次按 groupId 查都返回空。 */
let queryMisses = 0;

vi.mock('chrome', () => ({}));

function setChrome(): void {
  (globalThis as unknown as { chrome: unknown }).chrome = {
    tabs: {
      get: (id: number, cb: (t: unknown) => void) => {
        const t = TABS.get(id);
        const g = globalThis as unknown as { chrome: { runtime: { lastError: unknown } } };
        if (!t) {
          g.chrome.runtime.lastError = { message: `No tab with id: ${id}.` };
          cb(undefined);
          return;
        }
        g.chrome.runtime.lastError = undefined;
        cb(t);
      },
      query: (info: unknown, cb: (t: unknown[]) => void) => {
        const q = (info ?? {}) as { groupId?: number; windowId?: number };
        let all = Array.from(TABS.values());
        if (q.groupId !== undefined) {
          if (queryMisses > 0) {
            // 模拟 MV3 下 tabGroups 索引尚未落库：按 groupId 查拿到空
            queryMisses -= 1;
            cb([]);
            return;
          }
          all = all.filter(t => t.groupId === q.groupId);
        }
        if (q.windowId !== undefined) all = all.filter(t => t.windowId === q.windowId);
        cb(all);
      },
      create: (props: Record<string, unknown>, cb: (t: unknown) => void) => {
        const id = NEXT_ID++;
        const tab = {
          id,
          windowId: props.windowId ?? 1,
          groupId: -1,
          active: props.active ?? false,
          url: props.url,
          title: String(props.url ?? ''),
        };
        TABS.set(id, tab);
        created.push(tab);
        (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = undefined;
        cb(tab);
      },
      remove: (id: number, cb: () => void) => {
        removed.push(id);
        TABS.delete(id);
        (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = undefined;
        cb();
      },
      ungroup: (id: number, cb: () => void) => {
        ungrouped.push(id);
        const t = TABS.get(id);
        if (t) t.groupId = -1;
        (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = undefined;
        cb();
      },
      update: (id: number, props: Record<string, unknown>, cb: (t: unknown) => void) => {
        const t = TABS.get(id);
        if (t) Object.assign(t, props);
        (globalThis as unknown as { chrome: { runtime: { lastError: unknown } } }).chrome.runtime.lastError = undefined;
        cb(t);
      },
      group: (opts: unknown, cb: (groupId: number) => void) => {
        const o = (opts ?? {}) as { groupId?: number; tabIds?: number[] };
        const gid = o.groupId ?? 5;
        for (const tid of o.tabIds ?? []) {
          const t = TABS.get(tid);
          if (t) t.groupId = gid;
        }
        cb(gid);
      },
      onRemoved: { addListener: () => {} },
      onCreated: { addListener: () => {} },
      onUpdated: { addListener: () => {} },
    },
    runtime: { lastError: undefined as unknown },
    storage: {
      local: {
        get: (_key: unknown, cb: (result: Record<string, unknown>) => void) => cb({}),
        set: (_items: unknown, cb: () => void) => cb(),
      },
    },
    tabGroups: {
      query: (_f: unknown, cb: (g: unknown[]) => void) => cb([]),
      update: (_id: number, _props: unknown, cb: () => void) => cb(),
    },
    windows: {
      // createSession(background) 走 _ensureBackgroundWindow
      create: (props: Record<string, unknown>, cb: (w: unknown) => void) => {
        const id = 900;
        const tabId = NEXT_ID++;
        const tab = { id: tabId, windowId: id, groupId: -1, active: true, url: 'about:blank', title: '' };
        TABS.set(tabId, tab);
        cb({ ...props, id, tabs: [tab] });
      },
    },
    debugger: { onDetach: { addListener: () => {} } },
  };
}

async function freshStore() {
  const mod = await import('./store');
  return new mod.BrowserSessionStore();
}

beforeEach(() => {
  TABS = new Map();
  NEXT_ID = 100;
  created.length = 0;
  removed.length = 0;
  ungrouped.length = 0;
  queryMisses = 0;
  setChrome();
});

describe('createSession 自检', () => {
  it('打完组后索引延迟一拍，重查拿到 tab 即成功（不再误判 not found）', async () => {
    const store = await freshStore();
    // 让第一次按 groupId 的查询落空，重查时恢复
    queryMisses = 1;

    const out = await store.createSession({
      url: 'https://jobs.bytedance.com/experienced/position',
      title: '字节招聘岗位搜索',
      background: false,
    });

    expect(out.created).toBe(true);
    expect(out.session.sessionId).toMatch(/^s_/);
    expect(created).toHaveLength(1);
    expect(removed).toHaveLength(0);
  });

  it('attachCurrentSession 自检失败时只取消分组，不关用户的 tab', async () => {
    const store = await freshStore();
    // 用户本来就开着的那个 tab
    const userId = NEXT_ID++;
    TABS.set(userId, {
      id: userId, windowId: 1, groupId: -1, active: true,
      url: 'https://user.example/page', title: '用户的页面',
    });
    // 让它成为当前活动 tab（attach_current 读的就是这个）
    //
    // 两次按 groupId 查都落空 → 自检失败
    queryMisses = 2;

    await expect(
      store.attachCurrentSession({ title: '我的会话' }),
    ).rejects.toThrow(/not found/i);

    // 关键：这是用户的 tab，只能 ungroup 还回去，绝不能 remove
    expect(removed).toHaveLength(0);
    expect(ungrouped).toHaveLength(1);
    expect(ungrouped[0]).toBe(userId);
    expect(TABS.get(userId)?.groupId).toBe(-1);
  });

  it('重查仍为空时抛错，并把刚建的 tab 关掉（不留孤儿）', async () => {
    const store = await freshStore();
    // 两次查询都落空 → 自检失败
    queryMisses = 2;

    await expect(
      store.createSession({
        url: 'https://jobs.bytedance.com/experienced/position',
        title: '字节招聘岗位搜索',
        background: false,
      }),
    ).rejects.toThrow(/not found/i);

    // 关键：tab 建出来了，但失败时必须回收，否则模型重试会不断堆积
    expect(created).toHaveLength(1);
    expect(removed).toHaveLength(1);
    expect(removed[0]).toBe(created[0].id);
    expect(TABS.size).toBe(0);
  });
});
