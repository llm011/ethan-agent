// 端到端验证「问本页」摘要缓存：
//   1. 首次点击 → 请求模型，结果写入 chrome.storage.session
//   2. 再次点击（同一 URL）→ 不请求模型，直接展示缓存 + 刷新按钮
//   3. 点「刷新」→ 跳过缓存重新请求，原地替换当前条目
//   4. 刷新页面后再次点击 → 本次浏览器会话内仍命中缓存
import { chromium } from 'playwright';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createServer } from 'node:http';

const EXT = resolve(process.cwd(), 'dist');
const TIMEOUT = 20000;
const log = (...a) => console.log('[cache]', ...a);
let failures = 0;
function check(name, cond, extra = '') {
  const ok = Boolean(cond);
  if (!ok) failures++;
  log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? ' — ' + extra : ''}`);
  return ok;
}

let chatCalls = 0;
const ARTICLE = '这是一篇用于测试摘要缓存的文章。'.repeat(40);
const srv = createServer((req, res) => {
  if (req.url === '/api/chat') {
    chatCalls++;
    const n = chatCalls;
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' });
    const text = `## 概述\n第 ${n} 次生成的摘要\n\n## 要点\n- 要点一\n- 要点二\n`;
    res.write(`data: ${JSON.stringify({ content: text })}\n\n`);
    res.write(`data: ${JSON.stringify({ done: true })}\n\n`);
    res.end();
    return;
  }
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
  res.end(`<!doctype html><html><head><title>缓存测试页</title></head><body><article><h1>缓存测试页</h1><p>${ARTICLE}</p></article></body></html>`);
});
await new Promise(r => srv.listen(0, '127.0.0.1', r));
const PORT = srv.address().port;
const BASE = `http://127.0.0.1:${PORT}`;

const EXE = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined;
const ctx = await chromium.launchPersistentContext(mkdtempSync(join(tmpdir(), 'cache-')), {
  headless: false,
  ...(EXE ? { executablePath: EXE } : {}),
  args: ['--headless=new', `--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});

const waitFor = async (fn, timeout = 8000, interval = 100) => {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    if (await fn()) return true;
    await new Promise(r => setTimeout(r, interval));
  }
  return false;
};

try {
  let sw = ctx.serviceWorkers()[0];
  if (!sw) sw = await ctx.waitForEvent('serviceworker', { timeout: TIMEOUT });
  const extId = new URL(sw.url()).host;
  const popupUrl = `chrome-extension://${extId}/popup.html`;
  await sw.evaluate(async ({ port }) => {
    await chrome.storage.local.set({
      serverUrl: `ws://127.0.0.1:${port}/ws/browser`,
      token: 'test-token',
    });
  }, { port: PORT });

  const page = await ctx.newPage();
  await page.goto(BASE, { timeout: TIMEOUT });

  // 点指令后 popup 会自己 window.close()，所以每次都新开一个 popup 页
  const clickAskPage = async () => {
    const pop = await ctx.newPage();
    await pop.goto(popupUrl, { timeout: TIMEOUT });
    await pop.waitForTimeout(400);
    // popup 是普通 tab 打开的，先让页面成为活动 tab，popup 里的 tabs.query 才会指向它
    await page.bringToFront();
    await pop.waitForTimeout(150);
    await pop.locator('.cmd-btn', { hasText: '问本页' }).first().click({ timeout: 5000 }).catch(() => {});
    // popup 执行成功后会自己 window.close()，不要再操作它
    await new Promise(r => setTimeout(r, 300));
    if (!pop.isClosed()) await pop.close().catch(() => {});
  };

  // 1. 首次点击 → 请求模型
  await clickAskPage();
  const firstOk = await waitFor(async () => {
    const t = await page.locator('#__ethan_result_panel_body').innerText().catch(() => '');
    return t.includes('第 1 次生成的摘要');
  });
  check('首次点击请求模型并展示结果', firstOk, `calls=${chatCalls}`);
  await page.waitForTimeout(400);
  const cachedRaw = await sw.evaluate(() => chrome.storage.session.get('resultCacheV1'));
  const cacheKeys = Object.keys(cachedRaw?.resultCacheV1 || {});
  check('结果写入 storage.session 缓存', cacheKeys.length === 1, `keys=${cacheKeys}`);
  check('首次结果没有刷新提示', !(await page.locator('#__ethan_result_panel_body').innerText()).includes('来自本次会话缓存'));

  // 2. 再次点击 → 命中缓存，不请求模型
  await clickAskPage();
  const secondOk = await waitFor(async () => {
    const t = await page.locator('#__ethan_result_panel_body').innerText().catch(() => '');
    return t.includes('来自本次会话缓存');
  });
  await page.waitForTimeout(500);
  check('再次点击不重新请求模型', chatCalls === 1, `calls=${chatCalls}`);
  check('展示缓存提示与刷新按钮', secondOk && (await page.locator('#__ethan_result_panel_refresh').isVisible()));
  const cachedBody = await page.locator('#__ethan_result_panel_body').innerText();
  check('展示的是缓存内容', cachedBody.includes('第 1 次生成的摘要'));

  // 3. 点刷新 → 重新请求并覆盖缓存，原地替换
  await page.locator('#__ethan_result_panel_refresh').click({ timeout: 5000 });
  const refreshedOk = await waitFor(async () => {
    const t = await page.locator('#__ethan_result_panel_body').innerText().catch(() => '');
    return t.includes('第 2 次生成的摘要');
  });
  await page.waitForTimeout(500);
  check('点刷新重新请求模型', refreshedOk && chatCalls === 2, `calls=${chatCalls}`);
  const idxText = await page.locator('#__ethan_result_panel_idx').innerText();
  check('刷新原地替换条目（不新增一条）', idxText === '1/1', `idx=${idxText}`);
  check('刷新后不再显示缓存提示', !(await page.locator('#__ethan_result_panel_body').innerText()).includes('来自本次会话缓存'));
  const cachedRaw2 = await sw.evaluate(() => chrome.storage.session.get('resultCacheV1'));
  const entry2 = Object.values(cachedRaw2?.resultCacheV1 || {})[0];
  check('刷新结果覆盖缓存', String(entry2?.markdown || '').includes('第 2 次生成的摘要'));

  // 4. 刷新页面后再次点击 → 本次浏览器会话内仍命中
  await page.reload({ timeout: TIMEOUT });
  await page.waitForTimeout(300);
  await clickAskPage();
  const afterReload = await waitFor(async () => {
    const t = await page.locator('#__ethan_result_panel_body').innerText().catch(() => '');
    return t.includes('第 2 次生成的摘要') && t.includes('来自本次会话缓存');
  });
  await page.waitForTimeout(400);
  check('页面刷新后仍命中会话缓存', afterReload && chatCalls === 2, `calls=${chatCalls}`);

  log(`\n=== ${failures === 0 ? 'ALL PASS' : failures + ' FAILURE(S)'} ===`);
} finally {
  await ctx.close().catch(() => {});
  await new Promise(r => srv.close(r));
}
process.exit(failures === 0 ? 0 : 1);
