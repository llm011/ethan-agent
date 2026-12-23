/* eslint-disable */
// 本地内联的协议常量与类型,不依赖任何外部包。
// 只保留 sessions.* / tabs.* / pages.* 命名空间,供扩展各模块共享。
export type * from './types';

// 指令「展示偏好」（顺序/移出弹窗/展示数量）的纯语义在单独模块里，带单测；
// 这里只补上读写 storage 的那一层，并 re-export 出去让 UI 拿到同一套类型与常量。
import {
  type CommandPrefs,
  POPUP_COMMAND_LIMIT_KEY,
  HIDDEN_COMMAND_IDS_KEY,
  DEFAULT_COMMAND_PREFS,
  DEFAULT_HIDDEN_COMMAND_IDS,
  DEFAULT_POPUP_COMMAND_LIMIT,
  hasExistingCommandPrefs,
  normalizeLimit,
  normalizeHiddenIds,
  resolveCommandPrefs,
  selectPopupCommands,
} from './command-prefs';
export * from './command-prefs';

export const BROWSER_RPC_VERSION = 1;

// chrome.alarms 名称：定期唤醒 SW / 确保 offscreen 存活。
export const KEEPALIVE_ALARM = 'ethan-browser-keepalive';

// 定时自动休息：定期扫描所有 tab，把「昨天及更早打开」且不在保护名单里的
// tab discard 掉（见 background/index.ts 与 session-store/tab-rest.ts）。
export const AUTO_REST_ALARM = 'ethan-browser-auto-rest';
export const AUTO_REST_INTERVAL_MINUTES = 30;

export interface ServerConfig {
  serverUrl: string; // 如 ws://localhost:8900/ws/browser
  token: string;
  clientName?: string; // 本端名称,用于多浏览器区分(缺省时服务端自动分配)
  instanceId?: string; // 本浏览器安装实例标识,用于区分「同浏览器重连」和「两台浏览器撞名」
}

/** 把 ws://host/ws/browser 转成 http://host（wss→https）。 */
export function wsToHttp(wsUrl: string): string {
  return wsUrl
    .replace(/^wss:/, 'https:')
    .replace(/^ws:/, 'http:')
    .replace(/\/ws\/browser\/?$/, '');
}

/** 首次调用时生成并持久化浏览器实例标识。同一浏览器始终返回同一个值。 */
export async function ensureInstanceId(): Promise<string> {
  const { instanceId } = await chrome.storage.local.get(['instanceId']);
  if (instanceId) return instanceId;
  const fresh =
    typeof globalThis.crypto?.randomUUID === 'function'
      ? globalThis.crypto.randomUUID()
      : `inst-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  try {
    await chrome.storage.local.set({ instanceId: fresh });
  } catch {
    // storage 写失败(极罕见)就退化为每次连接随机,服务端按无 instanceId 处理
    return fresh;
  }
  return fresh;
}

/** 从 chrome.storage.local 读 serverUrl/token/clientName/instanceId，缺 serverUrl/token 则返回 null。 */
export async function readServerConfig(): Promise<ServerConfig | null> {
  const { serverUrl, token, clientName } = await chrome.storage.local.get([
    'serverUrl', 'token', 'clientName',
  ]);
  if (!serverUrl || !token) return null;
  const instanceId = await ensureInstanceId();
  return {
    serverUrl,
    token,
    clientName: clientName || undefined,
    instanceId: instanceId || undefined,
  };
}

export const BROWSER_RPC_METHODS = {
  authenticate: 'browser.authenticate',
  sessionsCreate: 'sessions.create',
  sessionsAttachCurrent: 'sessions.attachCurrent',
  sessionsList: 'sessions.list',
  sessionsRename: 'sessions.rename',
  sessionsRelease: 'sessions.release',
  sessionsClose: 'sessions.close',
  sessionsUpdate: 'sessions.update',
  tabsOpen: 'tabs.open',
  tabsList: 'tabs.list',
  tabsUserList: 'tabs.userList',
  tabsSearch: 'tabs.search',
  tabsAttach: 'tabs.attach',
  tabsActive: 'tabs.active',
  tabsActivate: 'tabs.activate',
  tabsClose: 'tabs.close',
  tabsAttachBatch: 'tabs.attachBatch',
  tabsDetach: 'tabs.detach',
  tabsMove: 'tabs.move',
  tabsOrganize: 'tabs.organize',
  pagesSnapshot: 'pages.snapshot',
  pagesClick: 'pages.click',
  pagesFill: 'pages.fill',
  pagesType: 'pages.type',
  pagesPress: 'pages.press',
  pagesHover: 'pages.hover',
  pagesSelect: 'pages.select',
  pagesScroll: 'pages.scroll',
  pagesScrollIntoView: 'pages.scrollIntoView',
  pagesScreenshot: 'pages.screenshot',
  pagesGet: 'pages.get',
  pagesMouse: 'pages.mouse',
  pagesWait: 'pages.wait',
  pagesEval: 'pages.eval',
  pagesUpload: 'pages.upload',
  pagesSavePdf: 'pages.savePdf',
  networkStart: 'network.start',
  networkStop: 'network.stop',
  networkList: 'network.list',
  networkDetail: 'network.detail',
} as const;

// ── 页面助手指令（短指令）────────────────────────────────────
// 指令从 popup 列表 / 右键菜单 / 选中工具条触发，结果流式展示在页面右上角
// 结果面板。存 chrome.storage.local 的 'commands'；使用次数存 'commandUsage'。

export type CommandScope = 'page' | 'selection';

export interface EthanCommand {
  id: string;
  label: string;             // 展示名，如「摘要」
  icon: string;              // emoji 图标
  scope: CommandScope;       // page=整页正文 / selection=选中文字
  model?: string;            // 指定模型（如翻译走小模型）；空则用服务端默认
  /** 提示词模板，占位符：{content} 正文 / {selection} 选区 / {query} 补充提问（可空） */
  promptTemplate: string;
  builtin?: boolean;         // 内置指令（不可删，可改）
}

export const DEFAULT_COMMANDS: EthanCommand[] = [
  {
    id: 'ask-page', label: '问本页', icon: '💬', scope: 'page', builtin: true,
    promptTemplate:
      '下面是一篇网页的正文。请先用中文给出结构化摘要，然后等待我的后续提问。\n\n## 概述\n用 1-2 句话概括主旨。\n\n## 要点\n分条列出 3-6 个关键信息。\n\n正文如下：\n\n{content}',
  },
  {
    id: 'ask-selection', label: '就选中提问', icon: '🎯', scope: 'selection', builtin: true,
    promptTemplate:
      '下面是我选中的一段文字：\n\n{selection}\n\n请针对它回答我的问题{query}。',
  },
];

/**
 * 已下线的内置指令 id：升级后要把用户 storage 里残留的旧内置项一并清掉，
 * 否则删掉的指令会一直留在弹窗/右键菜单里。
 */
export const REMOVED_BUILTIN_COMMAND_IDS = [
  'translate',
  'translate-sel',
  'explain',
  'rewrite',
  'expand',
  'vocab',
  'polish',
  'summary',
] as const;

/**
 * 旧版内置指令的默认字段值 → 新版默认值。
 *
 * 只做「完全匹配」的迁移：用户自己改过的提示词/图标不动，避免升级覆盖用户定制。
 * 背景：`ask-page` 的默认提示词从「读完等提问」改成了「先输出结构化摘要再等提问」，
 * 但升级时 `withBuiltinDefaults` 只补缺失项、不会更新已存在的内置项，导致老用户
 * 点了「问本页」还是只回一句「已读完」。
 */
export const LEGACY_BUILTIN_FIELDS: Record<
  string,
  Array<{ field: 'promptTemplate' | 'icon' | 'label'; from: string; to: string }>
> = {
  'ask-page': [
    {
      field: 'promptTemplate',
      from:
        '下面是一篇网页的正文，请阅读后等待我的提问（我接下来会追问）。先用一句话说明你已读完，可以开始提问。\n\n正文如下：\n\n{content}',
      to: DEFAULT_COMMANDS[0]!.promptTemplate,
    },
  ],
  'ask-selection': [
    { field: 'icon', from: '❓', to: '🎯' },
  ],
};

/** 把旧版默认值迁移到新版（只迁移完全匹配旧默认值的字段）。 */
export function migrateBuiltinDefaults(saved: EthanCommand[]): EthanCommand[] {
  return saved.map(cmd => {
    if (cmd.builtin !== true) return cmd;
    const rules = LEGACY_BUILTIN_FIELDS[cmd.id];
    if (!rules) return cmd;
    let next = cmd;
    for (const rule of rules) {
      if (next[rule.field] !== rule.from) continue;
      if (next === cmd) next = { ...cmd };
      next[rule.field] = rule.to;
    }
    return next;
  });
}

function isRemovedBuiltin(cmd: EthanCommand): boolean {
  return (
    cmd.builtin === true &&
    (REMOVED_BUILTIN_COMMAND_IDS as readonly string[]).includes(cmd.id)
  );
}

/**
 * 把内置默认集里「用户列表中缺失」的指令补进来（按 id 合并）。
 * 保证扩展升级后新增的内置指令会自动出现，同时保留用户对已有指令的改动。
 */
export function withBuiltinDefaults(saved: EthanCommand[]): EthanCommand[] {
  const cleaned = migrateBuiltinDefaults(saved).filter(c => !isRemovedBuiltin(c));
  const removedAny = cleaned.length !== saved.length;
  let ordered = cleaned;
  // 从旧版本升级过来（脚本里删掉了旧内置项）时，把「问本页」挪到第一位；
  // 之后用户再在管理页手动调整顺序则照旧保留。
  if (removedAny) {
    const idx = ordered.findIndex(c => c.id === 'ask-page');
    if (idx > 0) {
      const [ask] = ordered.splice(idx, 1);
      if (ask) ordered = [ask, ...ordered];
    }
  }
  const ids = new Set(ordered.map(c => c.id));
  const missing = DEFAULT_COMMANDS.filter(c => !ids.has(c.id)).map(c => ({ ...c }));
  return [...ordered, ...missing];
}

/** 读用户指令；storage 为空时回落到内置默认集，并补齐缺失的内置项。 */
export async function readCommands(): Promise<EthanCommand[]> {
  const { commands } = await chrome.storage.local.get(['commands']);
  return withBuiltinDefaults(Array.isArray(commands) ? commands : []);
}

/** 写用户指令列表（options 页保存时用）。 */
export async function saveCommands(commands: EthanCommand[], prefs?: CommandPrefs): Promise<void> {
  await chrome.storage.local.set({ commands, ...(prefs ? commandPrefsFields(prefs) : {}) });
}

/** 恢复内置默认集（清空用户自定义）。展示偏好也一并回到默认，否则会残留指向已消失指令的隐藏标记。 */
export async function resetCommands(): Promise<void> {
  await chrome.storage.local.set({
    commands: DEFAULT_COMMANDS,
    [HIDDEN_COMMAND_IDS_KEY]: [...DEFAULT_HIDDEN_COMMAND_IDS],
    [POPUP_COMMAND_LIMIT_KEY]: DEFAULT_POPUP_COMMAND_LIMIT,
  });
}

/**
 * 读「popup 展示偏好」：顺序即 `commands` 次序，这里只读移出集合与展示数量。
 *
 * 全新安装回落到 DEFAULT_COMMAND_PREFS。老用户已有展示偏好，就完全按他们自己的来，
 * 不能被这次默认值变更悄悄改掉。
 */
export async function readCommandPrefs(): Promise<CommandPrefs> {
  const stored = await chrome.storage.local.get([
    'commands', POPUP_COMMAND_LIMIT_KEY, HIDDEN_COMMAND_IDS_KEY,
  ]);
  if (!hasExistingCommandPrefs(stored)) return { ...DEFAULT_COMMAND_PREFS };
  return resolveCommandPrefs(stored);
}

/** 写「popup 展示偏好」。 */
export async function saveCommandPrefs(prefs: CommandPrefs): Promise<void> {
  await chrome.storage.local.set(commandPrefsFields(prefs));
}

function commandPrefsFields(prefs: CommandPrefs) {
  return {
    [POPUP_COMMAND_LIMIT_KEY]: normalizeLimit(prefs.limit),
    [HIDDEN_COMMAND_IDS_KEY]: normalizeHiddenIds(prefs.hiddenIds),
  };
}

/**
 * popup 最终要渲染的指令：读指令 + 读偏好 + 应用「剔除移出 → 按 limit 截断」。
 * popup 只需调这一个函数，不必自己关心 storage 的键与语义。
 */
export async function readPopupCommands(): Promise<EthanCommand[]> {
  const [commands, prefs] = await Promise.all([readCommands(), readCommandPrefs()]);
  return selectPopupCommands(commands, prefs);
}

/** 使用次数计数（用于右键菜单取 top-N）。 */
export async function readCommandUsage(): Promise<Record<string, number>> {
  const { commandUsage } = await chrome.storage.local.get(['commandUsage']);
  return commandUsage && typeof commandUsage === 'object' ? commandUsage : {};
}

/** 指令使用次数 +1。 */
export async function bumpCommandUsage(id: string): Promise<void> {
  const usage = await readCommandUsage();
  usage[id] = (usage[id] || 0) + 1;
  await chrome.storage.local.set({ commandUsage: usage });
}

export const BROWSER_RPC_ERROR_CODE = {
  invalidRequest: -32600,
  methodNotFound: -32601,
  invalidParams: -32602,
  internalError: -32603,
  unauthorized: 4001,
  browserExtensionNotConnected: 4101,
  browserOperationFailed: 4102,
  browserSessionRequired: 4103,
  browserTabNotFound: 4104,
  browserTabClaimedByAnotherSession: 4105,
  browserTabGroupFailed: 4106,
  browserSessionNotFound: 4107,
  browserTabNotInSession: 4108,
  browserPageRefNotFound: 4109,
  browserPageOperationFailed: 4110,
} as const;
