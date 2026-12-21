/* eslint-disable */
// 短指令执行：popup / 右键菜单 / 选中工具条触发一条指令后，
//   1. 按 scope 取上下文（page → 正文 Markdown；selection → 选中文字）
//   2. 用上下文 + 可选 query 填 promptTemplate
//   3. 注入结果面板，开一条新结果，streamChat 把结果流式推进面板
//   4. 使用次数 +1（供右键菜单取 top-N）
//
// page 正文走 window.__ethanReader.extractMarkdown()（reader-extract.js）。
// selection 直接从页面读 window.getSelection()。

import { readCommands, bumpCommandUsage, type EthanCommand } from '../shared';
import { fetchFeishuDocMarkdown } from './reading-injector';
import { streamChat } from './chat-proxy';
import {
  getCachedCommandResult,
  setCachedCommandResult,
} from './result-cache';

const MAX_CONTENT = 12000;   // 正文/选区注入模型前的截断上限

function genId(): string {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}

/** 页面正文 Markdown：普通页面 DOM 抽取；飞书文档页面 → server 端 lark-doc skill 抓全文（双层缓存）。 */
async function getPageContent(tabId: number): Promise<string> {
  // 飞书文档：虚拟滚动 DOM 拿不全，优先本地 server 调 lark-doc skill 的 fetch 接口
  // （浏览器 24h 缓存 + skill 自身磁盘缓存，失败再退 DOM 抽取）
  try {
    const tab = await chrome.tabs.get(tabId);
    const url = tab?.url || '';
    if (url) {
      const full = await fetchFeishuDocMarkdown(tabId, url);
      if (full && full.markdown) return full.markdown;
    }
  } catch {
    /* 退到通用页面抽取 */
  }
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ['content/reader-extract.js'],
  }).catch(() => {});
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => (window as any).__ethanReader?.extractMarkdown()?.markdown || '',
  }).catch(() => []);
  return (results?.[0]?.result as string) || '';
}

/** 当前选中文字。 */
async function getSelectionText(tabId: number): Promise<string> {
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => (window.getSelection()?.toString() || '').trim(),
  }).catch(() => []);
  return (results?.[0]?.result as string) || '';
}

function fillTemplate(tpl: string, vars: { content?: string; selection?: string; query?: string }): string {
  return tpl
    .replace(/\{content\}/g, (vars.content || '').slice(0, MAX_CONTENT))
    .replace(/\{selection\}/g, (vars.selection || '').slice(0, MAX_CONTENT))
    // {query} 前置一个空格，空 query 时整体消失，模板里写「解释{query}：」读起来自然
    .replace(/\{query\}/g, vars.query ? '（' + vars.query + '）' : '');
}

/**
 * 执行一条指令。selectionText/query 可由调用方直接传（选中工具条场景），
 * 不传则 background 自行从页面读取。
 *
 * 整页指令（如「问本页」）的结果会缓存到 chrome.storage.session（按 commandId+URL），
 * 同一页面在本次浏览器会话内再次点击直接复用，不再重新调用模型；传 `refresh: true`
 * 可跳过缓存重新生成并覆盖（对应结果面板里的「刷新」按钮）。
 * 选区指令不缓存：同一 URL 下每次选中的文字都不同。
 */
export async function runCommand(
  tabId: number,
  commandId: string,
  extra: { selectionText?: string; query?: string; refresh?: boolean } = {},
): Promise<{ ok: boolean; error?: string }> {
  const commands = await readCommands();
  const cmd = commands.find(c => c.id === commandId);
  if (!cmd) return { ok: false, error: 'command_not_found' };

  // 整页指令的结果缓存：命中时直接展示，不再提取正文/请求模型
  const cacheable = cmd.scope === 'page' && !extra.query;
  let pageUrl = '';
  if (cacheable) {
    try {
      const tab = await chrome.tabs.get(tabId);
      pageUrl = tab?.url || '';
    } catch {
      pageUrl = '';
    }
  }
  if (cacheable && pageUrl && !extra.refresh) {
    const cached = await getCachedCommandResult(cmd.id, pageUrl);
    if (cached) {
      const requestId = genId();
      try {
        await chrome.scripting.executeScript({
          target: { tabId },
          files: ['content/result-panel.js'],
        });
        await chrome.tabs.sendMessage(tabId, {
          target: 'result', type: 'newResult',
          title: cmd.label,
          sessionId: cached.sessionId,
          requestId,
          focusInput: cmd.id === 'ask-page',
          markdown: cached.markdown,
          cached: true,
          commandId: cmd.id,
          refreshable: true,
        });
      } catch {
        return { ok: false, error: '面板注入失败（页面可能不允许）' };
      }
      void bumpCommandUsage(commandId);
      return { ok: true };
    }
  }

  // 取上下文
  let content = '';
  let selection = extra.selectionText || '';
  try {
    if (cmd.scope === 'page') {
      content = await getPageContent(tabId);
      if (!content) return { ok: false, error: '未能提取到正文' };
    } else {
      if (!selection) selection = await getSelectionText(tabId);
      if (!selection) return { ok: false, error: '请先选中文字' };
    }
  } catch (e: any) {
    return { ok: false, error: '当前页面不支持（' + String(e?.message || e) + '）' };
  }

  const prompt = fillTemplate(cmd.promptTemplate, { content, selection, query: extra.query });

  // 注入结果面板，开一条新结果
  const requestId = genId();
  // 仅 ask-page 是多轮场景需要 sessionId；单次指令（摘要等）不传，避免服务端无谓持久化
  const sessionId = cmd.id === 'ask-page' ? 'cmd-' + genId() : '';
  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ['content/result-panel.js'],
    });
    await chrome.tabs.sendMessage(tabId, {
      target: 'result', type: 'newResult',
      // content script 侧监听 newResult 消息（见下）
      // ask-page 是「读完正文后我来追问」的场景，让面板自动聚焦追问框
      title: cmd.label, sessionId, requestId, focusInput: cmd.id === 'ask-page',
      commandId: cmd.id,
      refreshable: cacheable,
      // 面板点「刷新」时传 replace，让新结果原地替换旧条目而不是再堆一条
      replaceCurrent: extra.refresh === true,
    });
  } catch (e: any) {
    return { ok: false, error: '面板注入失败（页面可能不允许）' };
  }

  // ask-page 是「首轮塞正文、后续追问」的多轮场景 → 带 sessionId 走多轮；
  // 单次指令（摘要等）不带 sessionId（btw=true），服务端不持久化 session 历史。
  // 追问时 sendFollowUp 会带同一个 sessionId（单次指令为空 → 追问也走单轮，不拼历史）。
  void streamChat(tabId, requestId, prompt, {
    uiTarget: 'result',
    model: cmd.model,
    sessionId: sessionId,
    onComplete: (text, error) => {
      if (!cacheable || !pageUrl || error || !text) return;
      void setCachedCommandResult({
        commandId: cmd.id,
        url: pageUrl,
        title: cmd.label,
        markdown: text,
        sessionId,
        updatedAt: Date.now(),
      });
    },
  });
  void bumpCommandUsage(commandId);
  return { ok: true };
}
