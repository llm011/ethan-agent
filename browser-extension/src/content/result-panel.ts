/* eslint-disable */
// 页面内结果面板（经典脚本，不能 import）：右上角浮层，流式展示指令/对话结果。
//
// 所有页面内 AI 指令（summary/翻译/解释/写作…）的结果都往这里灌。挂到
// window.__ethanResultPanel，供 background 注入后调用。UI 风格对齐 overlay.ts
// 的卡片，但独立 DOM（id __ethan_result_panel）与消息通道（target='result'）。
//
// 消息协议（background → 本脚本，均带 target:'result'）：
//   { type:'chatChunk', requestId, delta }  流式追加
//   { type:'chatDone',  requestId, error? } 本轮结束
// 面板 → background：
//   { type:'result:chat', requestId, prompt, sessionId }  追问（走多轮）
//   { type:'reading:saveKnowledge', title, content }       存知识库（复用现有通道）

/* @inline: shared/markdown */
declare const renderMarkdown: typeof import('../shared/markdown').renderMarkdown;
declare const escapeHtml: typeof import('../shared/markdown').escapeHtml;

interface ResultItem {
  title: string;       // 指令名，如「摘要」「翻译」
  sessionId: string;   // 多轮追问共用一个 session
  markdown: string;    // 累积的结果文本
  done: boolean;
  error?: string;
  aborted?: boolean;   // 用户点击「停止」中止
  cached?: boolean;    // 来自本次浏览器会话缓存（未重新请求模型）
  commandId?: string;  // 整页指令 id，供「刷新」重新生成
  refreshable?: boolean; // 是否支持「刷新」（整页指令才有缓存可绕过）
}

interface EthanResultPanelApi {
  // 开一条新结果：显示面板、切到新条目、返回该条目的 requestId 供 background 回推。
  newResult(opts: { title: string; sessionId: string; requestId: string }): void;
  show(): void;
  hide(): void;
}

(function () {
  const w = window as any;
  if (w.__ethanResultPanel) return;

  const PANEL_ID = '__ethan_result_panel';
  const Z = 2147483646;

  let items: ResultItem[] = [];
  let cur = -1;                       // 当前查看的结果索引
  let activeReqId = '';               // 正在流式接收的 requestId
  let activeItem: ResultItem | null = null;  // 正在流式回填的目标（与 cur 解耦，翻页不影响）
  const MAX_ITEMS = 20;

  function isDark(): boolean {
    return window.matchMedia('(prefers-color-scheme: dark)').matches;
  }
  function genId(): string {
    return Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  }

  // ── DOM ──────────────────────────────────────────────────────

  function build(): HTMLElement {
    const dark = isDark();
    const host = document.createElement('div');
    host.id = PANEL_ID;
    host.style.cssText = [
      'position:fixed', 'top:16px', 'right:16px', 'width:360px', 'max-height:40vh',
      'display:flex', 'flex-direction:column', 'z-index:' + Z,
      'font-family:-apple-system,system-ui,"PingFang SC",sans-serif', 'font-size:13px',
      'color:' + (dark ? '#e6e8ec' : '#1f2430'),
      'background:' + (dark ? 'rgba(28,31,38,0.98)' : 'rgba(255,255,255,0.98)'),
      'border:1px solid ' + (dark ? 'rgba(255,255,255,0.12)' : 'rgba(0,0,0,0.12)'),
      'border-radius:12px', 'box-shadow:0 8px 32px rgba(0,0,0,0.22)',
      'backdrop-filter:blur(8px)', 'overflow:hidden',
    ].join(';');

    host.innerHTML = [
      // header（点击除按钮外区域可折叠主体）
      '<div id="' + PANEL_ID + '_head" style="display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid ' + (dark ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.08)') + ';flex-shrink:0;cursor:pointer;user-select:none">',
      '  <span style="font-size:15px">🦊</span>',
      '  <strong id="' + PANEL_ID + '_title" style="flex:1;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">结果</strong>',
      '  <button id="' + PANEL_ID + '_prev" title="上一条" style="border:none;background:none;cursor:pointer;color:inherit;font-size:13px;padding:2px 5px;opacity:0.6">‹</button>',
      '  <span id="' + PANEL_ID + '_idx" style="font-size:11px;opacity:0.6;min-width:28px;text-align:center">-</span>',
      '  <button id="' + PANEL_ID + '_next" title="下一条" style="border:none;background:none;cursor:pointer;color:inherit;font-size:13px;padding:2px 5px;opacity:0.6">›</button>',
      '  <span id="' + PANEL_ID + '_chevron" style="font-size:11px;opacity:0.6;transition:transform 0.2s;margin-left:2px">▼</span>',
      '  <button id="' + PANEL_ID + '_close" title="关闭" style="border:none;background:none;cursor:pointer;color:inherit;font-size:14px;padding:2px 6px">✕</button>',
      '</div>',
      // 可折叠主体 wrapper（body + actions + followup
      '<div id="' + PANEL_ID + '_bodyWrap" style="display:flex;flex-direction:column;flex:1;min-height:0;overflow:hidden;transition:flex 0.2s ease,min-height 0.2s ease">',
      '  <div id="' + PANEL_ID + '_body" style="flex:1;overflow-y:auto;padding:12px;line-height:1.6;min-height:0;word-break:break-word"></div>',
      '  <div id="' + PANEL_ID + '_actions" style="display:flex;gap:6px;padding:8px 12px;border-top:1px solid ' + (dark ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.08)') + ';flex-shrink:0">',
      '    <button id="' + PANEL_ID + '_copy" style="flex:none;padding:5px 10px;border:1px solid ' + (dark ? '#374151' : '#e5e7eb') + ';border-radius:6px;background:none;color:inherit;cursor:pointer;font-size:12px">复制</button>',
      '    <button id="' + PANEL_ID + '_kb" style="flex:none;padding:5px 10px;border:1px solid ' + (dark ? '#374151' : '#e5e7eb') + ';border-radius:6px;background:none;color:inherit;cursor:pointer;font-size:12px">存知识库</button>',
      '    <button id="' + PANEL_ID + '_refresh" title="页面内容变了？重新生成" style="display:none;flex:none;padding:5px 10px;border:1px solid ' + (dark ? '#374151' : '#e5e7eb') + ';border-radius:6px;background:none;color:inherit;cursor:pointer;font-size:12px">刷新</button>',
      '    <button id="' + PANEL_ID + '_stop" style="display:none;margin-left:auto;flex:none;padding:5px 10px;border:1px solid #b91c1c;border-radius:6px;background:#fef2f2;color:#b91c1c;cursor:pointer;font-size:12px;font-weight:500">停止生成</button>',
      '  </div>',
      '  <div id="' + PANEL_ID + '_followup" style="display:flex;gap:6px;align-items:flex-end;padding:0 12px 12px">',
      '    <textarea id="' + PANEL_ID + '_input" rows="1" placeholder="追问…" style="flex:1;resize:none;padding:7px 9px;border-radius:8px;border:1px solid ' + (dark ? '#374151' : '#e5e7eb') + ';background:' + (dark ? '#2a2e37' : '#fff') + ';color:inherit;font-size:13px;font-family:inherit;line-height:1.4;max-height:80px;outline:none"></textarea>',
      '    <button id="' + PANEL_ID + '_send" style="flex:none;padding:7px 12px;border:none;border-radius:8px;background:#0d9488;color:#fff;font-size:13px;cursor:pointer">发送</button>',
      '  </div>',
      '</div>',
    ].join('');

    document.documentElement.appendChild(host);

    // header 点击折叠；按钮用 addEventListener + stopPropagation 防止冒泡触发折叠
    // （不用 inline onclick，避免被严格 CSP 拦截）
    let collapsed = false;
    const head = host.querySelector('#' + PANEL_ID + '_head') as HTMLElement;
    const wrap = host.querySelector('#' + PANEL_ID + '_bodyWrap') as HTMLElement;
    const chevron = host.querySelector('#' + PANEL_ID + '_chevron') as HTMLElement;
    if (head && wrap) {
      head.addEventListener('click', () => {
        collapsed = !collapsed;
        if (collapsed) {
          wrap.style.flex = '0 0 0px';
          wrap.style.minHeight = '0';
          if (chevron) chevron.style.transform = 'rotate(-90deg)';
        } else {
          wrap.style.flex = '1';
          wrap.style.minHeight = '0';
          if (chevron) chevron.style.transform = 'rotate(0deg)';
        }
      });
    }

    const closeBtn = host.querySelector('#' + PANEL_ID + '_close') as HTMLElement;
    if (closeBtn) { closeBtn.addEventListener('click', (e) => { e.stopPropagation(); hide(); }); }
    const prevBtn = host.querySelector('#' + PANEL_ID + '_prev') as HTMLElement;
    if (prevBtn) { prevBtn.addEventListener('click', (e) => { e.stopPropagation(); nav(-1); }); }
    const nextBtn = host.querySelector('#' + PANEL_ID + '_next') as HTMLElement;
    if (nextBtn) { nextBtn.addEventListener('click', (e) => { e.stopPropagation(); nav(1); }); }
    (host.querySelector('#' + PANEL_ID + '_copy') as HTMLElement).onclick = copyCur;
    (host.querySelector('#' + PANEL_ID + '_kb') as HTMLElement).onclick = saveKb;
    (host.querySelector('#' + PANEL_ID + '_stop') as HTMLElement).onclick = cancelActive;
    (host.querySelector('#' + PANEL_ID + '_refresh') as HTMLElement).onclick = refreshCur;

    const input = host.querySelector('#' + PANEL_ID + '_input') as HTMLTextAreaElement;
    input.addEventListener('input', () => {
      input.style.height = 'auto';
      input.style.height = Math.min(input.scrollHeight, 80) + 'px';
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendFollowUp(); }
    });
    (host.querySelector('#' + PANEL_ID + '_send') as HTMLElement).onclick = sendFollowUp;

    return host;
  }

  function el(id: string): HTMLElement | null {
    return document.getElementById(PANEL_ID + '_' + id);
  }
  function panel(): HTMLElement {
    return document.getElementById(PANEL_ID) || build();
  }

  function show() { panel().style.display = 'flex'; }
  function hide() {
    const p = document.getElementById(PANEL_ID);
    if (p) p.style.display = 'none';
  }

  // ── 渲染 ─────────────────────────────────────────────────────

  function render() {
    if (cur < 0 || !items[cur]) return;
    const it = items[cur];
    const title = el('title'); if (title) title.textContent = it.title;
    const idx = el('idx'); if (idx) idx.textContent = (cur + 1) + '/' + items.length;
    const body = el('body');
    if (body) {
      if (it.error) {
        body.innerHTML = '<span style="color:#ef4444">错误: ' + escapeHtml(it.error) + '</span>';
      } else if (!it.markdown) {
        body.innerHTML = '<span style="color:#9aa0aa;font-style:italic">思考中…</span>';
      } else {
        let html = renderMarkdown(it.markdown);
        if (it.cached) html += '<div style="margin-top:8px;color:#9aa0aa;font-size:11px;font-style:italic">来自本次会话缓存 · 页面内容有变化可点「刷新」重新总结</div>';
        if (it.aborted) html += '<div style="margin-top:8px;color:#9aa0aa;font-size:12px;font-style:italic">— 已停止生成 —</div>';
        body.innerHTML = html;
      }
      body.scrollTop = body.scrollHeight;
    }
    const refreshBtn = el('refresh') as HTMLButtonElement | null;
    if (refreshBtn) {
      refreshBtn.style.display = it.refreshable ? 'inline-flex' : 'none';
      refreshBtn.disabled = !!activeReqId;
      refreshBtn.style.opacity = activeReqId ? '0.5' : '1';
    }
  }

  function nav(dir: number) {
    const n = cur + dir;
    if (n < 0 || n >= items.length) return;
    cur = n;
    render();
  }

  function copyCur() {
    if (cur < 0 || !items[cur]) return;
    navigator.clipboard.writeText(items[cur].markdown).then(() => flash('copy', '已复制'));
  }

  function saveKb() {
    if (cur < 0 || !items[cur] || !items[cur].markdown) return;
    const it = items[cur];
    const title = it.title + ' · ' + (document.title || '');
    chrome.runtime.sendMessage(
      { type: 'reading:saveKnowledge', title, content: it.markdown },
      (resp) => flash('kb', resp?.ok ? '已存 ✓' : '失败'),
    );
  }

  function flash(btnId: string, text: string) {
    const b = el(btnId) as HTMLButtonElement | null;
    if (!b) return;
    const old = b.textContent;
    b.textContent = text;
    setTimeout(() => { b.textContent = old; }, 1500);
  }

  /** 刷新当前整页指令结果：跳过缓存重新生成，原地替换当前条目。 */
  function refreshCur() {
    if (cur < 0 || !items[cur]) return;
    const it = items[cur];
    if (!it.commandId || !it.refreshable || activeReqId) return;
    try {
      chrome.runtime.sendMessage(
        { type: 'run-command', commandId: it.commandId, refresh: true },
        (resp: any) => {
          if (!resp?.ok) flash('refresh', resp?.error || '失败');
        },
      );
    } catch {
      flash('refresh', '失败');
    }
  }

  /** 切换「停止生成」按钮显示：有流式请求显示、没有就隐藏 */
  function syncStopBtn() {
    const stopBtn = el('stop') as HTMLButtonElement | null;
    if (!stopBtn) return;
    stopBtn.style.display = activeReqId ? 'inline-flex' : 'none';
  }

  /** 取消当前正在流式的请求（由停止按钮触发）。 */
  function cancelActive() {
    if (!activeReqId) return;
    const rid = activeReqId;
    try {
      chrome.runtime.sendMessage({ type: 'cancel-chat', requestId: rid }).catch(() => {});
    } catch {}
  }

  function sendFollowUp() {
    const input = el('input') as HTMLTextAreaElement | null;
    if (!input || cur < 0 || !items[cur]) return;
    const q = input.value.trim();
    if (!q || activeReqId) return;   // 有正在进行的请求则忽略
    input.value = '';
    input.style.height = 'auto';

    const base = items[cur];
    // 追问延用当前结果的 session，走多轮
    const reqId = genId();
    activeReqId = reqId;
    syncStopBtn();
    const it: ResultItem = { title: '追问：' + q.slice(0, 20), sessionId: base.sessionId, markdown: '', done: false };
    pushItem(it);
    activeItem = it;   // 回填目标锁定到这条，翻页改 cur 也不会串
    chrome.runtime.sendMessage({ type: 'result:chat', requestId: reqId, prompt: q, sessionId: base.sessionId });
  }

  function pushItem(it: ResultItem) {
    items.push(it);
    if (items.length > MAX_ITEMS) items.shift();
    cur = items.length - 1;
    show();
    render();
    syncStopBtn();
  }

  // ── 对外 API ─────────────────────────────────────────────────

  function newResult(opts: {
    title: string; sessionId: string; requestId: string;
    markdown?: string; cached?: boolean; commandId?: string;
    refreshable?: boolean; replaceCurrent?: boolean;
  }) {
    const hasCached = typeof opts.markdown === 'string' && opts.markdown.length > 0;
    // 同一页面重复点同一条整页指令（命中缓存或点刷新）时复用已有条目，
    // 避免面板里堆出一排一模一样的摘要。
    const existingIdx = opts.commandId
      ? items.findIndex(it => it.commandId === opts.commandId)
      : -1;
    if (existingIdx >= 0) {
      const existing = items[existingIdx]!;
      existing.title = opts.title;
      existing.sessionId = opts.sessionId;
      existing.markdown = opts.markdown || '';
      existing.done = hasCached;
      existing.error = undefined;
      existing.aborted = false;
      existing.cached = !!opts.cached;
      existing.refreshable = !!opts.refreshable;
      cur = existingIdx;
      activeReqId = hasCached ? '' : opts.requestId;
      activeItem = hasCached ? null : existing;
      show();
      render();
      syncStopBtn();
      return;
    }
    const it: ResultItem = {
      title: opts.title, sessionId: opts.sessionId, markdown: opts.markdown || '',
      done: hasCached, cached: !!opts.cached, commandId: opts.commandId,
      refreshable: !!opts.refreshable,
    };
    activeReqId = hasCached ? '' : opts.requestId;
    pushItem(it);
    activeItem = hasCached ? null : it;   // 回填目标锁定到这条，翻页改 cur 也不会串
    syncStopBtn();
  }

  // ── 消息监听 ─────────────────────────────────────────────────

  function removePanel() {
    const p = document.getElementById(PANEL_ID);
    if (p) p.remove();
  }

  function onMessage(msg: any) {
    if (msg?.target !== 'result') return;
    if (msg.type === 'removeResultPanel') {
      removePanel();
      return;
    }
    if (msg.type === 'newResult') {
      // background 注入面板后开一条新结果（无法直接调 window API，走消息）
      newResult({
        title: msg.title, sessionId: msg.sessionId, requestId: msg.requestId,
        markdown: msg.markdown, cached: msg.cached, commandId: msg.commandId,
        refreshable: msg.refreshable, replaceCurrent: msg.replaceCurrent,
      });
      // ask-page 等场景：读完正文后让用户直接追问，自动聚焦输入框
      if (msg.focusInput) {
        const input = el('input') as HTMLTextAreaElement | null;
        if (input) setTimeout(() => input.focus(), 50);
      }
      return;
    }
    if (msg.type === 'chatChunk' && msg.requestId === activeReqId) {
      // 回填到 activeItem 而非 items[cur]：流式期间用户翻页改了 cur 也不会串到别条
      const it = activeItem;
      if (it && !it.done) { it.markdown += msg.delta || ''; if (items[cur] === it) render(); }
    } else if (msg.type === 'chatDone' && msg.requestId === activeReqId) {
      const it = activeItem;
      if (it) {
        it.done = true;
        if (msg.error && msg.error.includes('取消')) {
          it.aborted = true;  // 用户取消：显示「已停止生成」而非 error
        } else if (msg.error) {
          it.error = msg.error;
        }
        if (msg.aborted && !it.error) it.aborted = true;
        if (items[cur] === it) render();
      }
      activeReqId = '';
      activeItem = null;
      syncStopBtn();
    }
  }

  if (!w.__ethanResultListenerAdded) {
    w.__ethanResultListenerAdded = true;
    chrome.runtime.onMessage.addListener((msg, _sender, _sendResponse) => {
      onMessage(msg);
      return false;
    });
  }

  const api: EthanResultPanelApi = { newResult, show, hide };
  w.__ethanResultPanel = api;
})();
