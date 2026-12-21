/* eslint-disable */
// Extension background (service worker) entry。
//
// MV3 service worker 会被 Chrome 每 ~30s 回收，无法持久保持 WS 连接。
// 解决方案：WS 连接由 offscreen document 托管（不会被回收），SW 只负责：
//   1. 启动时创建 offscreen document
//   2. 处理 offscreen 转发来的 RPC 请求（dispatch → chrome.debugger 等操作）
//   3. 响应 popup 的状态查询 / 手动重连（转发给 offscreen）
//   4. storage 变化时通知 offscreen 重连
//   5. alarm 定期确保 offscreen document 存在（兜底）

import {
  AUTO_REST_ALARM,
  AUTO_REST_INTERVAL_MINUTES,
  BROWSER_RPC_VERSION,
  KEEPALIVE_ALARM,
  readServerConfig,
} from '../shared';

import { BrowserSessionStore } from './session-store';
import { handleNativeRequest } from './rpc';
import { BrowserPageController } from './page-controller';
import { NetworkMonitor } from './network-monitor';
import { releaseCdpClient } from './cdp-client';
import { flushOpenTimes, forgetTab, recordTabOpened, reconcileOpenTimes } from './session-store/tab-open-times';
import { isScheduledAutoRestEnabled } from './session-store/tab-rest';
import { pushStep, updateStepStatus, removeOverlay } from './overlay-injector';
import { setupContextMenu, sendToEthan } from './context-menu';
import {
  startReading,
  readingChat,
  invalidateFeishuDocCache,
  readingListAnnotations,
  readingCreateAnnotation,
  readingDeleteAnnotation,
  readingSaveKnowledge,
} from './reading-injector';
import { streamChat, fetchModels, cancelStream } from './chat-proxy';
import { runCommand } from './command-runner';
import {
  registerTabPaletteMessages,
  registerTabPaletteCommands,
} from './tab-palette-host';

const sessionStore = new BrowserSessionStore();
const pageController = new BrowserPageController(sessionStore);
const networkMonitor = new NetworkMonitor(sessionStore);

const OFFSCREEN_URL = 'offscreen.html';
let offscreenCreating: Promise<void> | null = null;

// 需要推送到浮层的页面操作（method → action 名）
const STEP_METHODS: Record<string, string> = {
  'pages.snapshot': 'snapshot',
  'pages.click': 'click',
  'pages.fill': 'fill',
  'pages.type': 'type',
  'pages.press': 'press',
  'pages.hover': 'hover',
  'pages.select': 'select',
  'pages.scroll': 'scroll',
  'pages.scrollIntoView': 'scroll_into_view',
  'pages.screenshot': 'screenshot',
  'pages.get': 'get',
  'pages.mouse': 'mouse',
  'pages.wait': 'wait',
  'pages.eval': 'eval',
  'pages.upload': 'upload',
  'pages.savePdf': 'save_pdf',
};

/** 包装页面操作：执行前推送步骤到浮层，执行后更新状态 */
function withOverlay(action: string, handler: (params: any) => Promise<any>) {
  return async (params: any) => {
    // 推送步骤到浮层（fire-and-forget，不阻塞操作）
    let tabId: number | undefined;
    let stepTs: number | null = null;
    try {
      const activeTab = await sessionStore.getActiveTab({ sessionId: params.sessionId });
      tabId = activeTab.tab.tabId;
      stepTs = await pushStep(tabId, action, params);
    } catch {}

    try {
      const result = await handler(params);
      if (tabId != null && stepTs != null) {
        void updateStepStatus(tabId, stepTs, 'done');
      }
      return result;
    } catch (e) {
      if (tabId != null && stepTs != null) {
        void updateStepStatus(tabId, stepTs, 'error');
      }
      throw e;
    }
  };
}

// ── 系统通知（consent 授权等）───────────────────────────────

/** ws://host:port/path  ->  http://host:port ; wss -> https */
function wsToHttp(wsUrl: string): string {
  if (!wsUrl) return 'http://localhost:8900';
  if (wsUrl.startsWith('wss://')) return 'https://' + wsUrl.slice(6).split('/')[0];
  if (wsUrl.startsWith('ws://')) return 'http://' + wsUrl.slice(5).split('/')[0];
  if (wsUrl.startsWith('http://') || wsUrl.startsWith('https://')) {
    return wsUrl.replace(/\/$/, '');
  }
  return 'http://localhost:8900';
}

/** 打开或聚焦聊天页，并把用户带到指定 session */
async function openOrFocusChatPage(sessionId: string): Promise<void> {
  try {
    const stored = await chrome.storage.local.get(['serverUrl']);
    const httpBase = wsToHttp(stored.serverUrl || '');
    const target = sessionId ? `${httpBase}/chat/${encodeURIComponent(sessionId)}` : `${httpBase}/chat`;
    // 找有没有已打开的 ethan 聊天页（同 origin），有则聚焦 + 跳转
    let found: chrome.tabs.Tab | null = null;
    try {
      const tabs = await chrome.tabs.query({});
      let origin = '';
      try { origin = new URL(httpBase).origin; } catch {}
      for (const t of tabs) {
        if (!t?.url || !origin) continue;
        try {
          const u = new URL(t.url);
          if (u.origin === origin) {
            found = t;
            break;
          }
        } catch {}
      }
    } catch {}
    if (found && found.id != null) {
      await chrome.tabs.update(found.id, { active: true, url: target });
      try {
        if (found.windowId != null) {
          await chrome.windows.update(found.windowId, { focused: true });
        }
      } catch {}
      return;
    }
    // 没找到则新建标签页打开
    await chrome.tabs.create({ url: target, active: true });
  } catch (e) {
    console.warn('[EthanBrowser] open chat page failed', e);
    try {
      await chrome.tabs.create({
        url: 'http://localhost:8900/chat' + (sessionId ? `/${sessionId}` : ''),
        active: true,
      });
    } catch {}
  }
}

/** 发送系统通知：授权 consent 请求待确认 */
async function showConsentNotification(params: {
  request_id?: string; session_id?: string; tool?: string;
  description?: string; detail?: string; always?: boolean;
}): Promise<void> {
  const rid = params.request_id || '';
  const sid = params.session_id || '';
  const tool = params.tool || '工具调用';
  const desc = params.description || '需要你确认是否允许执行此操作';
  const nid = 'consent:' + rid + ':' + sid;
  try {
    const title = 'Ethan 需要你的确认';
    const message = String(tool) + ' — ' + String(desc);
    await chrome.notifications.create(nid, {
      type: 'basic',
      iconUrl: 'icons/icon-128.png',
      title,
      message: message.length > 180 ? message.slice(0, 177) + '...' : message,
      priority: 2,
      requireInteraction: true,
      buttons: [
        { title: '去处理' },
        { title: '稍后' },
      ],
    });
  } catch (e) {
    console.warn('[EthanBrowser] create notification failed', e);
  }
}

// 通知按钮：「去处理」跳转，「稍后」直接清除
chrome.notifications.onButtonClicked.addListener((notificationId, buttonIndex) => {
  if (!notificationId.startsWith('consent:')) return;
  if (buttonIndex === 0) {
    const parts = notificationId.split(':');
    // notificationId 形如 consent:rid:sid，sid 本身也可能含冒号所以取剩余
    const sid = parts.slice(2).join(':') || '';
    void openOrFocusChatPage(sid);
  }
  try { chrome.notifications.clear(notificationId); } catch {}
});

// 通知主体被点击：视为「去处理」
chrome.notifications.onClicked.addListener((notificationId) => {
  if (!notificationId.startsWith('consent:')) return;
  const parts = notificationId.split(':');
  const sid = parts.slice(2).join(':') || '';
  void openOrFocusChatPage(sid);
  try { chrome.notifications.clear(notificationId); } catch {}
});

/** 处理 Ethan server 推送过来的单向通知（非 RPC 请求） */
async function handleServerNotification(msg: { method?: string; params?: any }): Promise<void> {
  if (!msg.method) return;
  switch (msg.method) {
    case 'notify:consent_request':
      await showConsentNotification(msg.params || {});
      break;
    default:
      break;
  }
}

/** 移除某 tab 上的两个右上角容器（overlay 步骤面板 + result-panel 结果面板） */
async function removeTabPanels(tabId: number): Promise<void> {
  try {
    await removeOverlay(tabId);
  } catch {}
  try {
    // result-panel.ts 监听 message, type=removeResultPanel
    await chrome.tabs.sendMessage(tabId, { target: 'result', type: 'removeResultPanel' }).catch(() => {});
  } catch {}
}

/** 包装 release/close：结束前移除该 session 所有 tab 上的面板 */
async function wrapSessionEnd<T>(
  sessionId: string,
  fn: () => Promise<T>,
): Promise<T> {
  const tabs = await sessionStore.listTabs({ sessionId }).catch(() => null);
  const result = await fn();
  if (tabs && Array.isArray((tabs as any).tabs)) {
    for (const t of (tabs as any).tabs) {
      if (t?.tabId) void removeTabPanels(t.tabId as number);
    }
  }
  return result;
}

async function dispatch(message: unknown): Promise<unknown | null> {
  return handleNativeRequest(message, {
    createSession: params => sessionStore.createSession(params),
    attachCurrentSession: params => sessionStore.attachCurrentSession(params),
    listSessions: () => sessionStore.listSessions(),
    renameSession: params => sessionStore.renameSession(params),
    releaseSession: params => wrapSessionEnd(params.sessionId, () => sessionStore.releaseSession(params)),
    closeSession: params => wrapSessionEnd(params.sessionId, () => sessionStore.closeSession(params)),
    openTab: params => sessionStore.openTab(params),
    listTabs: params => sessionStore.listTabs(params),
    listUserTabs: () => sessionStore.listUserTabs(),
    searchTabs: params => sessionStore.searchTabs(params),
    attachTab: params => sessionStore.attachTab(params),
    getActiveTab: params => sessionStore.getActiveTab(params),
    activateTab: params => sessionStore.activateTab(params),
    closeTab: params => sessionStore.closeTab(params),
    attachBatchTabs: params => sessionStore.attachBatchTabs(params),
    detachTab: params => sessionStore.detachTab(params),
    moveTab: params => sessionStore.moveTab(params),
    organizeTabs: async params => {
      // popup 里的「旧标签自动休息」开关：默认开启，显式 false 才关闭。
      // 显式传了 restMode 的调用方优先（工具可以逐次覆盖）。
      let restMode = params.restMode;
      if (restMode === undefined) {
        try {
          const { autoRestTabs } = await chrome.storage.local.get('autoRestTabs');
          restMode = autoRestTabs === false ? 'off' : 'yesterday';
        } catch {
          restMode = 'yesterday';
        }
      }
      return sessionStore.organizeTabs({ ...params, restMode });
    },
    updateSession: params => sessionStore.updateSession(params),
    pageSnapshot: withOverlay('snapshot', params => pageController.snapshot(params)),
    pageClick: withOverlay('click', params => pageController.click(params)),
    pageFill: withOverlay('fill', params => pageController.fill(params)),
    pageType: withOverlay('type', params => pageController.type(params)),
    pagePress: withOverlay('press', params => pageController.press(params)),
    pageHover: withOverlay('hover', params => pageController.hover(params)),
    pageSelect: withOverlay('select', params => pageController.select(params)),
    pageScroll: withOverlay('scroll', params => pageController.scroll(params)),
    pageScrollIntoView: withOverlay('scroll_into_view', params => pageController.scrollIntoView(params)),
    pageScreenshot: withOverlay('screenshot', params => pageController.screenshot(params)),
    pageGet: withOverlay('get', params => pageController.get(params)),
    pageMouse: withOverlay('mouse', params => pageController.mouse(params)),
    pageWait: withOverlay('wait', params => pageController.wait(params)),
    pageEval: withOverlay('eval', params => pageController.eval(params)),
    pageUpload: withOverlay('upload', params => pageController.upload(params)),
    pageSavePdf: withOverlay('save_pdf', params => pageController.savePdf(params)),
    networkStart: params => networkMonitor.start(params),
    networkStop: params => networkMonitor.stop(params),
    networkList: params => networkMonitor.list(params),
    networkDetail: params => networkMonitor.detail(params),
  });
}

// ── offscreen document 管理 ──────────────────────────────────

// 全局标志：offscreen document 是否已创建。
// 避免重复调用 createDocument（即使 getContexts 误判也不会重复创建）。
let offscreenCreated = false;

async function hasOffscreenDocument(): Promise<boolean> {
  if (offscreenCreated) return true;
  try {
    const existingContexts = await chrome.runtime.getContexts({
      contextTypes: ['OFFSCREEN_DOCUMENT' as chrome.runtime.ContextType],
    });
    return existingContexts.length > 0;
  } catch {
    return false;
  }
}

async function ensureOffscreenDocument(): Promise<void> {
  if (offscreenCreating) {
    await offscreenCreating;
    return;
  }
  if (offscreenCreated) return;

  offscreenCreating = chrome.offscreen.createDocument({
    url: OFFSCREEN_URL,
    reasons: ['WEB_RTC' as chrome.offscreen.Reason],
    justification: 'Maintain persistent WebSocket connection to Ethan agent server',
  }).then(async () => {
    console.log('[EthanBrowser] offscreen document created');
    offscreenCreated = true;
    configPushed = false;  // 新 offscreen，需要重新推送
    // 直接推送配置，避免绕回 ensureOffscreenAndPushConfig 产生循环调用
    const cfg = await readServerConfig();
    if (cfg) {
      try {
        await chrome.runtime.sendMessage({ target: 'offscreen', type: 'config', config: cfg });
        configPushed = true;
        console.log('[EthanBrowser] config pushed to offscreen');
      } catch (e) {
        console.warn('[EthanBrowser] push config to offscreen failed', e);
      }
    }
  }).catch((e: any) => {
    if (!String(e?.message || '').includes('Only a single offscreen')) {
      console.warn('[EthanBrowser] create offscreen document failed', e);
    } else {
      offscreenCreated = true;
    }
  }).finally(() => {
    offscreenCreating = null;
  });

  await offscreenCreating;
}

// 启动时立即创建 offscreen document 并推送配置
void ensureOffscreenAndPushConfig();

// 初始化右键菜单
setupContextMenu();

/** 向 offscreen 发消息，带超时 */
async function sendToOffscreen(message: unknown, timeoutMs = 3000): Promise<any> {
  await ensureOffscreenDocument();
  return Promise.race([
    chrome.runtime.sendMessage(message).catch(e => {
      console.warn('[EthanBrowser] sendMessage to offscreen failed:', e);
      return null;
    }),
    new Promise<null>(resolve => setTimeout(() => resolve(null), timeoutMs)),
  ]);
}

// ── 消息路由 ──────────────────────────────────────────────────

// 创建 offscreen 后主动推送配置（只在首次推送，避免重复触发重连）
let configPushed = false;
async function ensureOffscreenAndPushConfig(): Promise<void> {
  await ensureOffscreenDocument();
  if (configPushed) return;  // 已推送过，不重复
  const cfg = await readServerConfig();
  if (cfg) {
    try {
      await chrome.runtime.sendMessage({ target: 'offscreen', type: 'config', config: cfg });
      configPushed = true;
      console.log('[EthanBrowser] config pushed to offscreen');
    } catch (e) {
      console.warn('[EthanBrowser] push config to offscreen failed', e);
    }
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  // 来自 offscreen：Ethan server 推送的单向通知（JSON-RPC notification，无 id）
  if (msg?.target === 'sw' && msg.server_notification === true && msg.payload) {
    void handleServerNotification(msg.payload);
    sendResponse({ ok: true });
    return false; // 同步响应即可，无异步
  }

  // 来自 offscreen 的配置请求
  if (msg?.target === 'sw' && msg.type === 'get_config') {
    readServerConfig().then(cfg => {
      sendResponse(cfg);
    }).catch(e => {
      sendResponse(null);
    });
    return true;
  }

  // 来自 offscreen 的 RPC 请求：dispatch 后返回结果
  if (msg?.target === 'sw' && msg.rpc !== undefined) {
    dispatch(msg.rpc).then(result => {
      sendResponse(result);
    }).catch(e => {
      sendResponse({ error: { message: String(e), code: -32603 } });
    });
    return true; // 异步 sendResponse
  }

  // 来自 popup 的状态查询 → 转发给 offscreen
  if (msg?.type === 'getStatus') {
    sendToOffscreen({ target: 'offscreen', type: 'get_status' }).then(resp => {
      sendResponse(resp ?? { connected: false, error: 'offscreen_no_response' });
    }).catch(e => {
      sendResponse({ connected: false, error: String(e?.message || e) });
    });
    return true;
  }

  // ── 辅助阅读模式 ────────────────────────────────────────────
  // 来自 popup：对当前 tab 启动辅助阅读模式
  if (msg?.type === 'reading:start') {
    (async () => {
      const tabId = msg.tabId ?? _sender.tab?.id;
      if (typeof tabId !== 'number') {
        sendResponse({ ok: false, error: 'no_tab' });
        return;
      }
      const r = await startReading(tabId, { nocache: !!msg.nocache });
      sendResponse(r);
    })();
    return true;
  }

  if (msg?.type === 'reading:refetch') {
    (async () => {
      const url = msg.url as string;
      if (url) await invalidateFeishuDocCache(url);
      sendResponse({ ok: true });
    })();
    return true;
  }

  // 来自 content script（reading-mode）：流式 AI 请求
  // msg.sessionId 存在时走多轮对话（服务端按 session 维护上下文），否则单轮（摘要）
  if (msg?.type === 'reading:chat') {
    const tabId = _sender.tab?.id;
    if (typeof tabId === 'number') {
      void readingChat(tabId, msg.requestId, msg.prompt, { sessionId: msg.sessionId });
    }
    sendResponse({ ok: true });  // 立即应答，结果通过 tabs.sendMessage 流式推回
    return true;
  }

  // 来自 content script（result-panel）：面板内追问，结果推回 target='result'
  if (msg?.type === 'result:chat') {
    const tabId = _sender.tab?.id;
    if (typeof tabId === 'number') {
      void streamChat(tabId, msg.requestId, msg.prompt, {
        uiTarget: 'result',
        sessionId: msg.sessionId,
        model: msg.model,
      });
    }
    sendResponse({ ok: true });
    return true;
  }

  // 来自结果面板/阅读面板：点「停止」按钮取消一条正在流式的请求
  if (msg?.type === 'cancel-chat' && typeof msg.requestId === 'string') {
    const ok = cancelStream(msg.requestId);
    sendResponse({ ok });
    return true;
  }

  // 来自 popup / 选中工具条：执行一条短指令，结果流式进页面右上角结果面板
  if (msg?.type === 'run-command') {
    (async () => {
      const tabId = msg.tabId ?? _sender.tab?.id;
      if (typeof tabId !== 'number') {
        sendResponse({ ok: false, error: 'no_tab' });
        return;
      }
      const r = await runCommand(tabId, msg.commandId, {
        selectionText: msg.selectionText,
        query: msg.query,
        refresh: msg.refresh === true,
      });
      sendResponse(r);
    })();
    return true;
  }

  // 来自 options 页：拉取可用模型列表（供指令选 model）
  if (msg?.type === 'list-models') {
    fetchModels().then(r => sendResponse(r)).catch(e =>
      sendResponse({ ok: false, error: String(e?.message || e) }));
    return true;
  }

  // 来自 content script：取某 URL 的标注
  if (msg?.type === 'reading:listAnnotations') {
    readingListAnnotations(msg.url).then(annotations => {
      sendResponse({ ok: true, annotations });
    });
    return true;
  }

  // 来自 content script：新建标注
  if (msg?.type === 'reading:createAnnotation') {
    readingCreateAnnotation(msg.payload).then(id => {
      sendResponse({ ok: id != null, id });
    });
    return true;
  }

  // 来自 content script：删除标注
  if (msg?.type === 'reading:deleteAnnotation') {
    readingDeleteAnnotation(msg.url, msg.id).then(ok => {
      sendResponse({ ok });
    });
    return true;
  }

  // 来自 content script：存知识库
  if (msg?.type === 'reading:saveKnowledge') {
    readingSaveKnowledge(msg.title, msg.content, msg.tags).then(r => {
      sendResponse(r);
    });
    return true;
  }

  // 来自 popup 的手动重连 → 推送配置 + 转发给 offscreen
  if (msg?.type === 'reconnect') {
    (async () => {
      try {
        await ensureOffscreenDocument();
        const cfg = await readServerConfig();
        if (cfg) {
          try {
            await chrome.runtime.sendMessage({ target: 'offscreen', type: 'config', config: cfg });
          } catch {}
        }
        const resp = await sendToOffscreen({ target: 'offscreen', type: 'reconnect' }, 5000);
        sendResponse(resp ?? { ok: false });
      } catch (e: any) {
        sendResponse({ ok: false, error: String(e?.message || e) });
      }
    })();
    return true;
  }

  return undefined;
});

// ── storage 变化 → 通知 offscreen 重连 ──────────────────────

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && (changes.serverUrl || changes.token)) {
    // 配置变化：读新配置推送给 offscreen，offscreen 收到后自动重连
    void (async () => {
      const cfg = await readServerConfig();
      if (cfg) {
        try {
          await chrome.runtime.sendMessage({ target: 'offscreen', type: 'config', config: cfg });
        } catch (e) {
          console.warn('[EthanBrowser] push updated config failed', e);
        }
      }
    })();
  }
});

// ── alarm 兜底：确保 offscreen document 存在 ─────────────────

chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.5 });

// 定时自动休息：每 30 分钟扫一遍所有 tab，把昨天及更早打开且不在保护名单里的
// tab discard 掉。只在 alarm 不存在时创建，避免 SW 每次唤醒都重置计时器。
function ensureAutoRestAlarm(): void {
  try {
    chrome.alarms.get(AUTO_REST_ALARM, existing => {
      if (existing) return;
      chrome.alarms.create(AUTO_REST_ALARM, {
        periodInMinutes: AUTO_REST_INTERVAL_MINUTES,
      });
      // 首次创建（安装/浏览器重启后的第一次唤醒）先跑一轮，不用等满一个周期
      void runScheduledAutoRest();
    });
  } catch {
    // alarms API 不可用时不影响扩展其他功能
  }
}
ensureAutoRestAlarm();

async function runScheduledAutoRest(): Promise<void> {
  try {
    const { autoRestTabs } = await chrome.storage.local.get('autoRestTabs');
    if (!isScheduledAutoRestEnabled(autoRestTabs)) return;
    const rest = await sessionStore.autoRestIdleTabs();
    if (rest.rested.length) {
      console.log(`[EthanBrowser] 自动休息了 ${rest.rested.length} 个旧标签`);
    }
  } catch (err) {
    // 定时任务失败不能影响扩展其他功能，也不反复重试
    console.warn('[EthanBrowser] scheduled auto-rest failed', err);
  }
}

chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === KEEPALIVE_ALARM) {
    // 定期确保 offscreen 存在并推送配置（如果 offscreen 已在则 no-op）
    void ensureOffscreenDocument();
  } else if (alarm.name === AUTO_REST_ALARM) {
    void runScheduledAutoRest();
  }
});

// ── tab 清理 ─────────────────────────────────────────────────

chrome.tabs.onRemoved.addListener(tabId => {
  void sessionStore.handleTabRemoved(tabId);
  void releaseCdpClient(tabId);
  void forgetTab(tabId);
});

// tab「打开时间」账本：Chrome 不暴露打开时间（lastAccessed 是「最近访问」），
// 要按「昨天及更早打开的」做自动休息就只能自己记。见 tab-open-times.ts。
//
// 记完立刻 flush，不等那 500ms 防抖：SW 空闲后会被回收，定时器跟着消失，
// 这条记录就丢了 —— 而丢掉 onCreated 记录的后果不只是少一条数据，是那个 tab
// 之后再也轮不到自动休息。
chrome.tabs.onCreated.addListener(tab => {
  if (typeof tab.id !== 'number') return;
  void (async () => {
    await recordTabOpened(tab.id!);
    await flushOpenTimes();
  })();
});

// service worker 每次启动时跟当前真实的 tab 集合对一遍，清掉已关闭的 id
// （浏览器重启后 id 会复用）。不给存量 tab 补记录 —— 原因见 reconcileOpenTimes。
void (async () => {
  try {
    const tabs = await chrome.tabs.query({});
    const ids = tabs
      .map(t => t.id)
      .filter((id): id is number => typeof id === 'number');
    await reconcileOpenTimes(ids);
  } catch {
    // 对不上就不动账本，后续判据会退回 lastAccessed（方向更保守）
  }
})();

// ── cookie 弹窗自动关闭 ───────────────────────────────────────
// 当 Ethan session 的 tab 加载完成时，注入 cookie-closer 脚本。
chrome.tabs.onUpdated.addListener((tabId, change, _tab) => {
  if (change.status !== 'complete') return;
  void (async () => {
    try {
      const { autoCloseCookies } = await chrome.storage.local.get('autoCloseCookies');
      if (autoCloseCookies === false) return;  // 默认开启，显式 false 才关闭
      // 只注入 Ethan session 管理的 tab
      const sessions = await sessionStore.listSessions();
      const ethanTabIds = new Set<number>();
      for (const s of sessions.sessions) {
        for (const t of s.tabs) {
          if (typeof t.tabId === 'number') ethanTabIds.add(t.tabId);
        }
      }
      if (!ethanTabIds.has(tabId)) return;
      await chrome.scripting.executeScript({
        target: { tabId },
        files: ['content/cookie-closer.js'],
      }).catch(() => {});  // chrome:// 等页面注入会失败，静默
    } catch {}
  })();
});

// ── 快捷键（manifest commands）─────────────────────────────────

chrome.commands.onCommand.addListener((command) => {
  if (command === 'toggle-overlay') {
    // 切换浮层：向当前激活 tab 注入 overlay 脚本（如果还没注入），然后发 toggle 消息
    void (async () => {
      try {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        if (!tab?.id) return;
        // 先确保 overlay.js 已注入
        await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          files: ['content/overlay.js'],
        }).catch(() => {});
        // 再发 toggle 消息
        await chrome.tabs.sendMessage(tab.id, { target: 'overlay', type: 'toggleOverlay' }).catch(() => {});
      } catch {}
    })();
    return;
  }

  if (command === 'extract-markdown') {
    // 提取页面正文为 Markdown，发给 Ethan
    void (async () => {
      try {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        if (!tab?.id) return;
        // 注入共享正文提取脚本（幂等），再调用 window.__ethanReader.extractMarkdown()
        await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          files: ['content/reader-extract.js'],
        }).catch(() => {});
        const results = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => (window as any).__ethanReader?.extractMarkdown() || null,
        }).catch(() => []);
        const info = results?.[0]?.result as
          | { markdown: string; length: number; title: string; url: string }
          | null
          | undefined;
        const md = info?.markdown || '';
        if (!md) return;
        // 截断超长内容
        const maxLen = 30000;
        const content = md.length > maxLen
          ? md.slice(0, maxLen) + '\n\n<!-- 已截断（共 ' + md.length + ' 字，前 ' + maxLen + ' 字）-->\n\n来源：' + (info?.url || '')
          : md;
        // 复用右键菜单的发送逻辑（发起对话 + 打开 redirect 页面）
        await sendToEthan(content);
      } catch {}
    })();
    return;
  }
});

// ── Tab 搜索命令面板 ─────────────────────────────────────────
// 独立于 ethan 的连接：只要扩展在，tab 搜索就能用。
registerTabPaletteMessages();
registerTabPaletteCommands();

console.log('[EthanBrowser] background started, rpc v' + BROWSER_RPC_VERSION);
