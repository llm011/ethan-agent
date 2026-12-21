// 端到端验证「含历史」搜索：浏览历史参与候选、按 URL 去重、点击历史条目重新打开。
import { chromium } from 'playwright';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createServer } from 'node:http';

const EXT = resolve(process.cwd(), 'dist');
const TIMEOUT = 20000;
const log = (...a) => console.log('[hist]', ...a);
let failures = 0;
function check(name, cond, extra = '') {
  const ok = Boolean(cond);
  if (!ok) failures++;
  log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? ' — ' + extra : ''}`);
  return ok;
}

const pages = {
  '/a': '<!doctype html><html><head><title>History Alpha Page</title></head><body><p id="p">alpha</p></body></html>',
  '/b': '<!doctype html><html><head><title>Open Beta Page</title></head><body><p id="p">beta</p></body></html>',
};
const srv = createServer((req, res) => {
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
  res.end(pages[req.url] || pages['/b']);
});
await new Promise(r => srv.listen(0, '127.0.0.1', r));
const BASE = `http://127.0.0.1:${srv.address().port}`;

// 可选覆盖 Chromium 路径：Playwright 版本对应的浏览器还没下载时，用现成的 Chrome for Testing。
const EXE = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined;
const ctx = await chromium.launchPersistentContext(mkdtempSync(join(tmpdir(), 'hist-')), {
  headless: false,
  ...(EXE ? { executablePath: EXE } : {}),
  args: ['--headless=new', `--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});

try {
  let sw = ctx.serviceWorkers()[0];
  if (!sw) sw = await ctx.waitForEvent('serviceworker', { timeout: TIMEOUT });

  // 1) 一个 tab 访问 /a 再导航到 /b：/a 是浏览历史但既不是开着的也不是最近关闭的
  const page = await ctx.newPage();
  await page.goto(`${BASE}/a`, { timeout: TIMEOUT });
  await page.goto(`${BASE}/b`, { timeout: TIMEOUT });
  await page.bringToFront();

  const perm = await sw.evaluate(async () => ({
    history: await chrome.permissions.contains({ permissions: ['history'] }),
    count: (await chrome.history.search({ text: '', maxResults: 100 })).length,
  }));
  check('扩展有 history 权限且浏览器记下了访问', perm.history && perm.count >= 2, JSON.stringify(perm));

  async function inject() {
    return sw.evaluate(async () => {
      const [t] = await chrome.tabs.query({ active: true, currentWindow: true });
      await chrome.scripting.executeScript({
        target: { tabId: t.id, allFrames: true }, files: ['content/tab-palette.js'],
      });
      return true;
    });
  }
  await inject();
  await page.keyboard.press('Meta+Shift+U', { timeout: 6000 });
  await page.waitForTimeout(300);
  const panel = page.locator('#__ethan_tab_palette');
  check('面板打开', (await panel.count()) === 1);
  await page.waitForTimeout(200);

  const q = page.locator('#__ethan_tab_palette .q');
  await q.fill('alpha');
  await page.waitForTimeout(500);
  const rows = page.locator('#__ethan_tab_palette .row');
  const texts = await rows.allTextContents();
  check(
    '默认含历史：能搜到仅存在于浏览历史的页面',
    texts.some(t => t.includes('History Alpha Page') && t.includes('访问')),
    JSON.stringify(texts),
  );
  // Alt+H 应能临时关掉历史，再按一次恢复
  await page.keyboard.press('Alt+h');
  await page.waitForTimeout(500);
  const offTexts = await rows.allTextContents();
  check('Alt+H 可临时关掉历史', !offTexts.some(t => t.includes('History Alpha Page')), JSON.stringify(offTexts));
  await page.keyboard.press('Alt+h');
  await page.waitForTimeout(500);
  const headers = await page.locator('#__ethan_tab_palette .hd').allTextContents();
  check('历史分组有「浏览历史」小标题', headers.includes('浏览历史'), JSON.stringify(headers));

  // 点击历史条目 → 新开 tab
  const beforePages = ctx.pages().length;
  await rows.first().click();
  await page.waitForTimeout(800);
  const afterPages = ctx.pages().length;
  const urls = ctx.pages().map(p => p.url());
  check('点击历史条目会重新打开该页面', afterPages === beforePages + 1 && urls.includes(`${BASE}/a`), JSON.stringify(urls));

  // 2) 还开着的页面不在历史里重复出现
  await page.bringToFront();
  await page.goto(`${BASE}/b`, { timeout: TIMEOUT });
  await inject();
  await page.keyboard.press('Meta+Shift+U', { timeout: 6000 });
  await page.waitForTimeout(300);
  await page.locator('#__ethan_tab_palette .q').fill('beta');
  await page.waitForTimeout(500);
  const betaRows = await page.locator('#__ethan_tab_palette .row').allTextContents();
  const betaHist = await page.locator('#__ethan_tab_palette .row .src').allTextContents();
  check(
    '开着的页面不重复出现在历史里',
    betaRows.filter(t => t.includes('Open Beta Page')).length === 1,
    JSON.stringify({ betaRows, betaHist }),
  );

  // 3) 空查询：按最近激活时间倒序 + 域名旁显示打开时长
  const q2 = page.locator('#__ethan_tab_palette .q');
  await q2.fill('');
  await page.waitForTimeout(500);
  const openRows = await page.locator('#__ethan_tab_palette .row:not(.closed)').allTextContents();
  check(
    '空查询时刚激活的页面排最上面',
    openRows.length >= 1 && openRows[0].includes('Open Beta Page'),
    JSON.stringify(openRows),
  );
  check(
    '开着的 tab 在域名旁显示打开时长',
    openRows.some(t => t.includes('打开') || t.includes('刚刚打开')),
    JSON.stringify(openRows),
  );
} finally {
  log('--- summary ---');
  log(failures === 0 ? 'ALL PASS' : `FAILED=${failures}`);
  await ctx.close().catch(() => {});
  await new Promise(r => srv.close(r));
}
process.exit(failures === 0 ? 0 : 1);
