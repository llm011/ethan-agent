/* eslint-disable */
// 指令管理页：增删改自定义指令、选 model，并管理「弹窗里展示什么」。
//
// 三件事在这里汇合，但职责分得很开：
//   1. **指令本身**（增删改提示词/图标/范围/模型）→ 读写 storage 的 'commands'
//   2. **展示顺序** → 就是 'commands' 数组的次序，拖动/上移下移都改它，不另存一份
//   3. **弹窗展示偏好**（移出弹窗 / 展示数量）→ 'hiddenCommandIds' + 'popupCommandLimit'
//
// 「移出弹窗」不是删除：指令仍留在 'commands' 里，右键菜单和选中工具条照常能用，
// 这里可从底部的简洁列表加回，不再占用主列表中的编辑卡片。
//
// 纯逻辑（排序/裁剪/移出集合的语义）都在 shared/command-prefs.ts，带单测；
// 这个文件只负责把它接到 DOM 上。

import {
  readCommands, saveCommands, resetCommands, DEFAULT_COMMANDS,
  readCommandPrefs, saveCommandPrefs,
  selectPopupCommands, hideFromPopup, restorePopupCommand, moveItem,
  pruneHiddenIds, normalizeLimit,
} from '../shared';

const $ = id => document.getElementById(id);

let commands = [];
let prefs = { hiddenIds: [], limit: 0 };
let models = [];   // [{id, description}]
let dragFromIndex = null;   // 拖动中的源下标

function status(text) {
  $('status').textContent = text;
  if (text) setTimeout(() => { if ($('status').textContent === text) $('status').textContent = ''; }, 2000);
}

function genId() {
  return 'cmd-' + Math.random().toString(36).slice(2, 8);
}

// 模型下拉：一个「服务端默认」空选项 + 拉到的模型 + 当前值（即使不在列表也保留）
function modelOptions(selected) {
  const opts = ['<option value="">（服务端默认）</option>'];
  const seen = new Set();
  for (const m of models) {
    seen.add(m.id);
    const label = m.description && m.description !== m.id ? `${m.id} · ${m.description}` : m.id;
    opts.push(`<option value="${escapeAttr(m.id)}"${m.id === selected ? ' selected' : ''}>${escapeHtml(label)}</option>`);
  }
  if (selected && !seen.has(selected)) {
    opts.push(`<option value="${escapeAttr(selected)}" selected>${escapeHtml(selected)}（未在列表）</option>`);
  }
  return opts.join('');
}

function escapeHtml(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
function escapeAttr(s) { return escapeHtml(s).replace(/"/g, '&quot;'); }

/** 弹窗当前实际展示的条数（用于顶部摘要，让「展示数量」这个设置看得见效果）。 */
function popupSummary() {
  const shown = selectPopupCommands(commands, prefs).length;
  const hidden = commands.length - selectPopupCommands(commands, { hiddenIds: prefs.hiddenIds, limit: 0 }).length;
  const parts = [`弹窗展示 ${shown} / ${commands.length} 条`];
  if (hidden > 0) parts.push(`其中 ${hidden} 条已移出`);
  return parts.join('，');
}

function render() {
  const list = $('list');
  list.innerHTML = '';

  const eligible = selectPopupCommands(commands, { ...prefs, limit: 0 });
  const shown = new Set(selectPopupCommands(commands, prefs));
  const indices = eligible.map(cmd => commands.indexOf(cmd));
  eligible.forEach((cmd, position) => {
    const i = indices[position];
    const card = document.createElement('div');
    card.className = 'card';
    card.draggable = true;
    card.dataset.index = String(i);

    // 序号 + 拖动把手 + 上移/下移：三种方式都能改顺序（拖动是给鼠标，
    // 上下移是给键盘/触屏，也方便精确定位到「上一条/下一条」）。
    card.innerHTML = `
      <div class="card-head">
        <span class="drag-handle" title="按住拖动调整顺序">⠿</span>
        <span class="pos">${position + 1}</span>
        <span style="font-size:18px">${escapeHtml(cmd.icon || '⚙️')}</span>
        <span class="name">${escapeHtml(cmd.label || '(未命名)')}</span>
        ${cmd.builtin ? '<span class="badge">内置</span>' : '<span class="badge">自定义</span>'}
        ${shown.has(cmd) ? '' : '<span class="badge">超出展示数量</span>'}
      </div>
      <div class="grid">
        <label>图标</label>
        <div class="row-inline">
          <div style="flex:none"><input class="icon-in" data-f="icon" value="${escapeAttr(cmd.icon || '')}" maxlength="4" /></div>
          <div><input data-f="label" value="${escapeAttr(cmd.label || '')}" placeholder="指令名，如 摘要" /></div>
        </div>
        <label>作用范围</label>
        <div class="row-inline">
          <div>
            <select data-f="scope">
              <option value="page"${cmd.scope === 'page' ? ' selected' : ''}>整页正文 {content}</option>
              <option value="selection"${cmd.scope === 'selection' ? ' selected' : ''}>选中文字 {selection}</option>
            </select>
          </div>
          <div>
            <select data-f="model">${modelOptions(cmd.model || '')}</select>
          </div>
        </div>
        <label>提示词</label>
        <div>
          <textarea data-f="promptTemplate" placeholder="用 {content}/{selection}/{query} 引用上下文">${escapeHtml(cmd.promptTemplate || '')}</textarea>
          <div class="ph-list">
            <span class="ph" data-ph="{content}">{content}</span>
            <span class="ph" data-ph="{selection}">{selection}</span>
            <span class="ph" data-ph="{query}">{query}</span>
          </div>
        </div>
      </div>
      <div class="card-actions">
        <button data-act="up" title="上移">↑ 上移</button>
        <button data-act="down" title="下移">↓ 下移</button>
        <button data-act="vis">移出弹窗</button>
        <button class="danger" data-act="del">${cmd.builtin ? '重置此项' : '删除'}</button>
      </div>
    `;

    // 字段编辑：即时写回内存对象 + 防抖保存
    card.querySelectorAll('[data-f]').forEach(el => {
      el.addEventListener('input', () => { cmd[el.dataset.f] = el.value; scheduleSave(); });
      el.addEventListener('change', () => { cmd[el.dataset.f] = el.value; scheduleSave(); });
    });
    // 占位符点击 → 插入到提示词末尾
    const ta = card.querySelector('[data-f="promptTemplate"]');
    card.querySelectorAll('.ph').forEach(ph => {
      ph.addEventListener('click', () => {
        const pos = ta.selectionStart ?? ta.value.length;
        ta.value = ta.value.slice(0, pos) + ph.dataset.ph + ta.value.slice(pos);
        cmd.promptTemplate = ta.value;
        ta.focus();
      });
    });

    // 上移 / 下移（边界上禁用，避免点了没反应却不知道是到头了）
    const up = card.querySelector('[data-act="up"]');
    const down = card.querySelector('[data-act="down"]');
    up.disabled = position === 0;
    down.disabled = position === eligible.length - 1;
    up.addEventListener('click', () => reorder(i, indices[position - 1]));
    down.addEventListener('click', () => reorder(i, indices[position + 1]));

    // 移出弹窗 —— 不是删除
    card.querySelector('[data-act="vis"]').addEventListener('click', async () => {
      await saveListChange(commands, hideFromPopup(cmd.id, prefs), '已移出弹窗，可在下方加回');
    });

    // 删除 / 重置
    card.querySelector('[data-act="del"]').addEventListener('click', () => resetOrDelete(cmd));

    // 拖拽排序
    card.addEventListener('dragstart', (e) => {
      dragFromIndex = i;
      card.classList.add('dragging');
      try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(i)); } catch {}
    });
    card.addEventListener('dragend', () => {
      dragFromIndex = null;
      card.classList.remove('dragging');
      list.querySelectorAll('.drop-target').forEach(n => n.classList.remove('drop-target'));
    });
    card.addEventListener('dragover', (e) => {
      if (dragFromIndex === null || dragFromIndex === i) return;
      e.preventDefault();
      card.classList.add('drop-target');
    });
    card.addEventListener('dragleave', () => card.classList.remove('drop-target'));
    card.addEventListener('drop', (e) => {
      e.preventDefault();
      card.classList.remove('drop-target');
      if (dragFromIndex === null) return;
      reorder(dragFromIndex, i);
    });

    list.appendChild(card);
  });

  renderHiddenSection();
  $('limitSummary').textContent = popupSummary();
}

/** 已移出的指令只显示简洁条目，仍然可以加回、重置或删除。 */
function renderHiddenSection() {
  const wrap = $('hiddenSection');
  if (!wrap) return;
  const hiddenCmds = prefs.hiddenIds
    .map(id => commands.find(c => c.id === id))
    .filter(Boolean);

  if (!hiddenCmds.length) {
    wrap.style.display = 'none';
    wrap.innerHTML = '';
    return;
  }
  wrap.style.display = '';
  wrap.innerHTML = `
    <div class="hidden-head">已移出弹窗（${hiddenCmds.length} 条，指令本身仍在右键菜单/选中工具条里可用）</div>
    <div class="hidden-list" id="hiddenList"></div>
  `;
  const hl = $('hiddenList');
  for (const cmd of hiddenCmds) {
    const row = document.createElement('div');
    row.className = 'hidden-row';
    row.innerHTML = `
      <span style="font-size:15px">${escapeHtml(cmd.icon || '⚙️')}</span>
      <span class="hidden-name">${escapeHtml(cmd.label || '(未命名)')}</span>
      <button data-act="restore">加回弹窗</button>
      <button class="danger" data-act="del">${cmd.builtin ? '重置此项' : '删除'}</button>
    `;
    row.querySelector('[data-act="restore"]').addEventListener('click', async () => {
      const next = restorePopupCommand(commands, cmd.id, prefs);
      await saveListChange(next.commands, next.prefs, '已加入弹窗');
    });
    row.querySelector('[data-act="del"]').addEventListener('click', () => resetOrDelete(cmd));
    hl.appendChild(row);
  }
}

/** 上下移 / 拖拽都落到这里：改 commands 次序 → 落库 → 重绘。 */
async function reorder(from, to) {
  const next = moveItem(commands, from, to);
  // 位置没变就别白写一次 storage、也别重绘（会打断正在编辑的输入）
  if (next.every((c, i) => c === commands[i])) return;
  commands = next;
  await saveCommands(commands);
  render();
}

/** 展示数量：读写 popupCommandLimit。0 = 不限。 */
function renderLimit() {
  const input = $('limitInput');
  if (!input) return;
  input.value = String(prefs.limit);
  const summary = $('limitSummary');
  if (summary) summary.textContent = popupSummary();
}

async function applyLimit(raw) {
  prefs = { ...prefs, limit: normalizeLimit(raw) };
  await saveCommandPrefs(prefs);
  renderLimit();
  render();
}

async function resetOrDelete(cmd) {
  const def = DEFAULT_COMMANDS.find(c => c.id === cmd.id);
  if (def && cmd.builtin) {
    const reset = commands.map(c => c.id === cmd.id ? { ...def } : c);
    const next = restorePopupCommand(reset, cmd.id, prefs);
    await saveListChange(next.commands, next.prefs, '已重置并显示在弹窗');
  } else {
    const next = commands.filter(c => c.id !== cmd.id);
    await saveListChange(next, pruneHiddenIds(prefs, next.map(c => c.id)), '已删除');
  }
}

async function persist() {
  await saveCommands(commands);
}

/** 指令与偏好一起落库，失败时保留当前界面并显示原因。 */
async function saveListChange(nextCommands, nextPrefs, message) {
  try {
    cancelPendingSave();
    await saveCommands(nextCommands, nextPrefs);
    commands = nextCommands;
    prefs = nextPrefs;
    render();
    status(message);
  } catch (error) {
    status(`保存失败：${error.message || error}`);
  }
}

// 编辑字段时防抖保存，避免每次按键都写 storage
let saveTimer = null;
function cancelPendingSave() {
  if (saveTimer === null) return false;
  clearTimeout(saveTimer);
  saveTimer = null;
  return true;
}
function scheduleSave() {
  cancelPendingSave();
  saveTimer = setTimeout(flushPendingSave, 600);
}
async function flushPendingSave() {
  if (!cancelPendingSave()) return;
  try {
    await persist();
    status('已保存');
  } catch (error) {
    status(`保存失败：${error.message || error}`);
  }
}

async function addCommand() {
  commands.push({
    id: genId(), label: '新指令', icon: '⚙️', scope: 'page',
    promptTemplate: '{content}', builtin: false,
  });
  await persist();
  render();
  // 滚到底部新卡片
  window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
}

async function resetAll() {
  if (!confirm('确定恢复默认指令集？所有自定义指令、顺序和弹窗展示设置都会被清除。')) return;
  cancelPendingSave();
  await resetCommands();
  commands = await readCommands();
  prefs = await readCommandPrefs();
  render();
  renderLimit();
  status('已恢复默认');
}

// 只刷新各卡片的 model 下拉，不整树 render，避免冲掉用户正在编辑的 textarea 焦点/未存输入
function refreshModelSelects() {
  document.querySelectorAll('select[data-f="model"]').forEach(sel => {
    const cmd = commands[Number(sel.closest('.card').dataset.index)];
    if (!cmd) return;
    sel.innerHTML = modelOptions(cmd.model || '');
  });
}

async function loadModels() {
  try {
    const resp = await chrome.runtime.sendMessage({ type: 'list-models' });
    if (resp?.ok && Array.isArray(resp.models)) {
      models = resp.models;
      refreshModelSelects();  // 仅更新下拉选项，保留正在编辑的输入
    }
  } catch { /* 拉不到就只能手填，忽略 */ }
}

$('add').addEventListener('click', addCommand);
$('reset').addEventListener('click', resetAll);

// 展示数量：输入即应用（防抖），并在失焦时归位成规范化后的值
let limitTimer = null;
$('limitInput')?.addEventListener('input', (e) => {
  const raw = e.target.value;
  if (limitTimer) clearTimeout(limitTimer);
  limitTimer = setTimeout(() => { void applyLimit(raw); }, 400);
});
$('limitInput')?.addEventListener('change', (e) => {
  if (limitTimer) { clearTimeout(limitTimer); limitTimer = null; }
  void applyLimit(e.target.value);
});

// 只提交未保存的编辑，不用旧快照覆盖已写入的指令。
window.addEventListener('blur', flushPendingSave);
document.addEventListener('visibilitychange', () => { if (document.hidden) void flushPendingSave(); });

(async function init() {
  commands = await readCommands();
  prefs = await readCommandPrefs();
  render();
  renderLimit();
  loadModels();
})();
