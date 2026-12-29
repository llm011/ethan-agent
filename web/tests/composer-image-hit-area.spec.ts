import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

// Build both renderers first. The browser serves the builds and synthetic API
// responses by interception; it never needs an Ethan server or Tauri bridge.
test.use({ serviceWorkers: 'block', viewport: { width: 320, height: 630 } });
const root = path.resolve(__dirname, '../..');
const origin = 'http://composer.test';
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGN0WNnDwMDAxAAGABFaAXlayXHOAAAAAElFTkSuQmCC';

for (const renderer of ['web', 'desktop'] as const) {
  test(`${renderer}: composer image gaps pass clicks through, thumbnails and controls still work`, async ({ page }) => {
    const build = path.join(root, renderer === 'web' ? 'web/out' : 'desktop/dist');
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || url.pathname.startsWith('/api/')) return route.abort();
      const requestPath = url.pathname === '/chat/synthetic/' ? '/chat/index.html' : url.pathname;
      const staticPath = requestPath.endsWith('/') ? `${requestPath}index.html` : requestPath;
      const types: Record<string, string> = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
      // Next can encode dynamic route directory names in exported asset URLs.
      for (const pathname of new Set([staticPath, decodeURIComponent(staticPath)])) {
        const file = path.resolve(build, `.${pathname}`);
        if (!file.startsWith(`${build}${path.sep}`)) return route.abort();
        const body = await readFile(file).catch(() => null);
        if (body) return route.fulfill({ body, contentType: types[path.extname(file)] });
      }
      return route.fulfill({ status: 404 });
    });
    await page.addInitScript((testOrigin) => {
      localStorage.setItem('ethan_token', 'synthetic-token');
      localStorage.setItem('ethan_api_url', testOrigin);
      const fetchAsset = window.fetch.bind(window);
      window.fetch = async (request, options) => {
        const url = new URL(request instanceof Request ? request.url : request, location.origin);
        if (!url.pathname.startsWith('/api/')) return fetchAsset(request, options);
        if (url.pathname.endsWith('/sessions/synthetic')) return Response.json({
          id: 'synthetic', title: 'Synthetic fixture', model: 'fake', has_more: false,
          messages: [{ id: 1, role: 'assistant', content: 'Synthetic answer', created_at: 1 }],
        });
        if (url.pathname.endsWith('/upload')) {
          const file = (options?.body as FormData).get('file') as File;
          return Response.json({ path: 'synthetic/note.txt', filename: file.name, size: file.size });
        }
        if (url.pathname.endsWith('/health')) return Response.json({ status: 'ok', version: 'test' });
        return Response.json({ ok: true, sessions: [], active_sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
      };
    }, origin);
    await page.goto(`${origin}${renderer === 'web' ? '/chat/synthetic/' : '/#/chat/synthetic'}`);
    await expect(page.getByText('Synthetic answer')).toBeVisible();
    const input = page.getByPlaceholder(/^输入消息/);
    await input.click();
    await page.keyboard.insertText('Synthetic draft');
    await expect(input).toHaveValue('Synthetic draft');
    await input.evaluate((el, base64) => {
      const clipboardData = new DataTransfer();
      const bytes = Uint8Array.from(atob(base64), ch => ch.charCodeAt(0));
      for (const name of ['first.png', 'second.png']) clipboardData.items.add(new File([bytes], name, { type: 'image/png' }));
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData, cancelable: true, bubbles: true }));
    }, png);

    const strip = page.getByRole('group', { name: '图片附件' });
    const thumbnail = strip.getByRole('button', { name: '预览 first.png' });
    const secondThumbnail = strip.getByRole('button', { name: '预览 second.png' });
    await expect(thumbnail).toBeVisible();
    await expect(secondThumbnail).toBeVisible();
    await expect.poll(() => thumbnail.locator('img').evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(2);
    await expect(strip).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);

    const positions = await strip.evaluate(el => {
      const chatInput = el.closest('.px-4.pb-4.pt-1')!;
      const composerRegion = chatInput.parentElement!;
      const stripBox = el.getBoundingClientRect();
      const regionBox = composerRegion.getBoundingClientRect();
      const y = stripBox.top + stripBox.height / 2;
      const [first, second] = Array.from(el.querySelectorAll('button:has(img)'), button => button.getBoundingClientRect());
      const points = [
        { x: (first.right + second.left) / 2, y },
        { x: stripBox.right - 12, y },
        { x: regionBox.left + 5, y },
      ];
      // Put controls behind the entire composer region, outside its ancestor
      // chain. A pass-through strip alone still leaves the parent swallowing clicks.
      composerRegion.style.position = 'relative';
      composerRegion.style.zIndex = '1';
      points.forEach(({ x, y }, i) => {
        const underlay = document.createElement('button');
        underlay.id = `underlay-${i}`;
        underlay.style.cssText = `position:fixed;left:${x - 4}px;top:${y - 4}px;width:8px;height:8px;z-index:0`;
        underlay.onclick = () => { underlay.dataset.clicked = 'true'; };
        composerRegion.before(underlay);
      });
      return points;
    });
    for (const [i, point] of positions.entries()) {
      await page.mouse.click(point.x, point.y);
      await expect(page.locator(`#underlay-${i}`)).toHaveAttribute('data-clicked', 'true');
    }

    await thumbnail.click();
    const dialog = page.getByRole('dialog', { name: '图片预览' });
    await expect(dialog.getByRole('img', { name: 'first.png' })).toBeVisible();
    await dialog.getByRole('button', { name: '下一张' }).click();
    await expect(dialog.getByRole('img', { name: 'second.png' })).toBeVisible();
    await dialog.getByRole('button', { name: '关闭' }).click();
    await expect(dialog).toBeHidden();
    const chooser = page.waitForEvent('filechooser');
    await page.getByTitle('附件 / 图片', { exact: true }).click();
    await (await chooser).setFiles({ name: 'note.txt', mimeType: 'text/plain', buffer: Buffer.from('Synthetic fixture') });
    const note = page.getByText(/note\.txt/);
    await expect(note).toBeVisible();

    await strip.getByRole('button', { name: '移除 first.png' }).click();
    await expect(thumbnail).toHaveCount(0);
    await expect(secondThumbnail).toBeVisible();
    await expect(note).toBeVisible();

    const shell = input.locator('xpath=ancestor::div[contains(@class,"rounded-2xl")][1]');
    await shell.evaluate((el, base64) => {
      const dataTransfer = new DataTransfer();
      const bytes = Uint8Array.from(atob(base64), ch => ch.charCodeAt(0));
      dataTransfer.items.add(new File([bytes], 'dropped.png', { type: 'image/png' }));
      for (const type of ['dragover', 'drop']) {
        el.dispatchEvent(new DragEvent(type, { dataTransfer, bubbles: true, cancelable: true }));
      }
    }, png);
    await expect(strip.getByRole('button', { name: '预览 dropped.png' })).toBeVisible();

    await input.click();
    await page.keyboard.insertText(' edited');
    await expect(input).toBeFocused();
    await expect(input).toHaveValue(/Synthetic draft/);
    await expect(input).toHaveValue(/edited/);
    await expect(shell).toHaveCSS('outline-width', '2px');
  });
}
