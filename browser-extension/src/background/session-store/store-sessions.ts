import type {
  BrowserSessionAttachCurrentParams,
  BrowserSessionAttachCurrentResult,
  BrowserSessionCloseParams,
  BrowserSessionCloseResult,
  BrowserSessionCreateParams,
  BrowserSessionCreateResult,
  BrowserSessionInfo,
  BrowserSessionListResult,
  BrowserSessionReleaseParams,
  BrowserSessionReleaseResult,
  BrowserSessionRenameParams,
  BrowserSessionRenameResult,
  BrowserSessionUpdateParams,
  BrowserSessionUpdateResult,
} from '../../shared';
import { DEFAULT_SESSION_URL } from './constants';
import { BrowserSessionStoreCore } from './store-core';
import type { StoredSession } from './types';
import {
  buildGroupTitle,
  createSessionId,
  getTabId,
} from './utils';
import {
  createTab,
  getCurrentActiveTab,
  groupTabs,
  removeTabs,
  updateGroup,
  updateGroupFull,
} from './chrome-api';

export class BrowserSessionStoreSessions extends BrowserSessionStoreCore {
  private _bgWindowId: number | undefined;
  private _bgWindowPromise: Promise<{ windowId: number | undefined; defaultTabId?: number }> | undefined;

  private async _getBackgroundWindow(): Promise<number | undefined> {
    if (this._bgWindowId == null) return undefined;
    try {
      const win = await new Promise<chrome.windows.Window | undefined>((resolve) => {
        chrome.windows.get(this._bgWindowId!, (w) => {
          if (chrome.runtime.lastError || !w) resolve(undefined);
          else resolve(w);
        });
      });
      // 只在窗口已销毁时清除；用户聚焦过仍可复用，不必每次新建窗口
      if (win) return this._bgWindowId;
      this._bgWindowId = undefined;
      return undefined;
    } catch {
      this._bgWindowId = undefined;
      return undefined;
    }
  }

  private async _ensureBackgroundWindow(): Promise<{ windowId: number | undefined; defaultTabId?: number }> {
    // 并发 create 复用同一 in-flight promise，避免各建一个背景窗口
    if (this._bgWindowPromise) return this._bgWindowPromise;
    const promise = (async () => {
      const existing = await this._getBackgroundWindow();
      if (existing != null) return { windowId: existing };
      const win = await new Promise<chrome.windows.Window>((resolve, reject) => {
        chrome.windows.create({ focused: false, type: 'normal' }, w => {
          if (chrome.runtime.lastError || !w) {
            reject(new Error(chrome.runtime.lastError?.message || 'Failed to create background window'));
          } else {
            resolve(w);
          }
        });
      });
      this._bgWindowId = win.id;
      const defaultTabId = win.tabs && win.tabs.length > 0 ? win.tabs[0].id : undefined;
      return { windowId: win.id, defaultTabId };
    })();
    this._bgWindowPromise = promise;
    try {
      return await promise;
    } finally {
      if (this._bgWindowPromise === promise) {
        this._bgWindowPromise = undefined;
      }
    }
  }

  async createSession(
    params: BrowserSessionCreateParams,
  ): Promise<BrowserSessionCreateResult> {
    await this.ensureLoaded();

    let windowId: number | undefined;
    let defaultTabId: number | undefined;
    if (params.background) {
      const bg = await this._ensureBackgroundWindow();
      windowId = bg.windowId;
      defaultTabId = bg.defaultTabId;
    }

    const tab = await createTab({
      url: params.url || DEFAULT_SESSION_URL,
      active: !params.background,
      ...(windowId != null ? { windowId } : {}),
    });
    // 先建新 tab 再删默认 tab：避免窗口最后一个 tab 被删时 Chrome 自动关窗口
    if (defaultTabId != null) {
      await new Promise<void>(resolve => {
        chrome.tabs.remove(defaultTabId, () => resolve());
      });
    }
    const tabId = getTabId(tab, 'Cannot create a session without tab id');
    const groupId = await groupTabs([tabId]);
    const now = Date.now();
    const session: StoredSession = {
      sessionId: createSessionId(),
      title: params.title,
      groupId,
      windowId: tab.windowId,
      activeTabId: tabId,
      createdAt: now,
      updatedAt: now,
    };

    await updateGroup(groupId, buildGroupTitle(session));
    if (params.color) {
      await updateGroupFull(groupId, { color: params.color as chrome.tabGroups.ColorEnum });
    }
    this.sessions.set(session.sessionId, session);
    let info: BrowserSessionInfo;
    try {
      // 刚打完组，存疑时按「索引延迟」多查一次，别把建好的 tab 误判成不存在。
      info = await this.reconcileSessionOrThrow(session, { retryOnEmpty: true });
    } catch (error) {
      // 走到这里 tab 已经建出来了。过去直接 throw，tab/group 全留着而 RPC 报
      // not found，模型以为没建成功就换参数重试——每次重试再留一个孤儿 tab。
      // 建不成就把刚建的东西收回去，让「失败」是真的失败，不是半成品。
      this.sessions.delete(session.sessionId);
      await new Promise<void>(resolve => {
        chrome.tabs.remove(tabId, () => resolve());
      });
      throw error;
    }
    await this.persist();

    return {
      created: true,
      session: info,
    };
  }

  async attachCurrentSession(
    params: BrowserSessionAttachCurrentParams,
  ): Promise<BrowserSessionAttachCurrentResult> {
    await this.ensureLoaded();

    const tab = await getCurrentActiveTab();
    const tabId = getTabId(tab, 'Cannot attach current tab without tab id');
    const existingSession = this.findSessionByGroup(tab.groupId, tab.windowId);
    if (existingSession) {
      const info = await this.reconcileSessionOrThrow(existingSession);
      await this.persist();
      return {
        attached: true,
        attachedTabId: tabId,
        session: info,
      };
    }

    const groupId = await groupTabs([tabId]);
    const now = Date.now();
    const session: StoredSession = {
      sessionId: createSessionId(),
      title: params.title,
      groupId,
      windowId: tab.windowId,
      activeTabId: tabId,
      createdAt: now,
      updatedAt: now,
    };

    await updateGroup(groupId, buildGroupTitle(session));
    if (params.color) {
      await updateGroupFull(groupId, { color: params.color as chrome.tabGroups.ColorEnum });
    }
    this.sessions.set(session.sessionId, session);
    let info: BrowserSessionInfo;
    try {
      // 同 createSession：刚打完组，查不到 tab 先按索引延迟重查一次。
      info = await this.reconcileSessionOrThrow(session, { retryOnEmpty: true });
    } catch (error) {
      // 与 createSession 同理：这里已经把用户的 tab 打进了新组，失败时必须回滚，
      // 否则留下一个「Ethan · xx」孤儿组且 session 没登记——下次 attach 还会再建一个。
      // 注意这是**用户的 tab**，不能像 createSession 那样直接 close：
      // 只取消分组，把 tab 还给用户。
      this.sessions.delete(session.sessionId);
      await new Promise<void>(resolve => {
        chrome.tabs.ungroup(tabId, () => resolve());
      });
      throw error;
    }
    await this.persist();

    return {
      attached: true,
      attachedTabId: tabId,
      session: info,
    };
  }

  async listSessions(): Promise<BrowserSessionListResult> {
    await this.ensureLoaded();

    const sessions: BrowserSessionInfo[] = [];
    for (const session of Array.from(this.sessions.values())) {
      const info = await this.reconcileSession(session);
      if (info) {
        sessions.push(info);
      }
    }

    await this.persist();
    return { sessions };
  }

  async renameSession(
    params: BrowserSessionRenameParams,
  ): Promise<BrowserSessionRenameResult> {
    await this.ensureLoaded();
    const session = this.getSessionOrThrow(params.sessionId);

    session.title = params.title;
    session.updatedAt = Date.now();
    await updateGroup(session.groupId, buildGroupTitle(session));
    const info = await this.reconcileSessionOrThrow(session);
    await this.persist();

    return {
      renamed: true,
      session: info,
    };
  }

  async releaseSession(
    params: BrowserSessionReleaseParams,
  ): Promise<BrowserSessionReleaseResult> {
    await this.ensureLoaded();
    const session = this.getSessionOrThrow(params.sessionId);
    await this.reconcileSessionOrThrow(session);
    this.sessions.delete(params.sessionId);
    await this.persist();

    return {
      released: true,
      sessionId: params.sessionId,
    };
  }

  async closeSession(
    params: BrowserSessionCloseParams,
  ): Promise<BrowserSessionCloseResult> {
    await this.ensureLoaded();
    const session = this.getSessionOrThrow(params.sessionId);
    const tabs = await this.getSessionTabsOrThrow(session);
    const closedTabIds = tabs.map(tab => tab.tabId);

    if (closedTabIds.length) {
      await removeTabs(closedTabIds);
    }
    this.sessions.delete(params.sessionId);
    await this.persist();

    return {
      closed: true,
      sessionId: params.sessionId,
      closedTabIds,
    };
  }

  async updateSession(
    params: BrowserSessionUpdateParams,
  ): Promise<BrowserSessionUpdateResult> {
    await this.ensureLoaded();
    const session = this.getSessionOrThrow(params.sessionId);

    if (params.title !== undefined) {
      session.title = params.title;
    }
    session.updatedAt = Date.now();

    const updateProps: { title: string; color?: chrome.tabGroups.ColorEnum } = {
      title: buildGroupTitle(session),
    };
    if (params.color) {
      updateProps.color = params.color as chrome.tabGroups.ColorEnum;
    }
    await updateGroupFull(session.groupId, updateProps);
    const info = await this.reconcileSessionOrThrow(session);
    await this.persist();

    return {
      updated: true,
      session: info,
    };
  }
}
