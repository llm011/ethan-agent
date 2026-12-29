import { expect, test, type Page } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

// Build both renderers first. The browser serves the builds and synthetic API
// responses by interception; it never needs an Ethan server or Tauri bridge.
test.use({ serviceWorkers: 'block', reducedMotion: 'reduce', viewport: { width: 320, height: 630 } });
const root = path.resolve(__dirname, '../..');
const origin = 'http://composer.test';
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGN0WNnDwMDAxAAGABFaAXlayXHOAAAAAElFTkSuQmCC';

type Renderer = 'web' | 'desktop';

async function openComposer(page: Page, renderer: Renderer, scenario: 'basic' | 'many' | 'history' = 'basic') {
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
  await page.addInitScript(({ testOrigin, scenario }) => {
    localStorage.setItem('ethan_token', 'synthetic-token');
    localStorage.setItem('ethan_api_url', testOrigin);
    const fetchAsset = window.fetch.bind(window);
    window.fetch = async (request, options) => {
      const url = new URL(request instanceof Request ? request.url : request, location.origin);
      if (!url.pathname.startsWith('/api/')) return fetchAsset(request, options);
      if (url.pathname.endsWith('/sessions/synthetic')) {
        const older = url.searchParams.has('before');
        if (older) {
          document.body.dataset.historyRequested = 'true';
          await new Promise<void>(resolve => window.addEventListener('synthetic:release-history', () => resolve(), { once: true }));
        }
        const message = (id: number, content: string) => ({ id, role: 'assistant', content, created_at: id });
        const messages = scenario === 'basic' ? [message(1, 'Synthetic answer')] : older
          ? [message(1, 'Synthetic older first'), message(2, 'Synthetic older second')]
          : Array.from({ length: 6 }, (_, i) => message(i + 10, `Synthetic message ${i + 1}`));
        return Response.json({ id: 'synthetic', title: 'Synthetic fixture', model: 'fake', has_more: scenario === 'history' && !older, messages });
      }
      if (url.pathname.endsWith('/upload')) {
        const file = (options?.body as FormData).get('file') as File;
        return Response.json({ path: 'synthetic/note.txt', filename: file.name, size: file.size });
      }
      if (url.pathname.endsWith('/health')) return Response.json({ status: 'ok', version: 'test' });
      return Response.json({ ok: true, sessions: [], active_sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
    };
  }, { testOrigin: origin, scenario });
  await page.goto(`${origin}${renderer === 'web' ? '/chat/synthetic/' : '/#/chat/synthetic'}`);
}

for (const renderer of ['web', 'desktop'] as const) {
  test(`${renderer}: composer image gaps pass clicks through, thumbnails and controls still work`, async ({ page }) => {
    await openComposer(page, renderer);
    const answer = page.getByText('Synthetic answer');
    await expect(answer).toBeVisible();
    const scrollport = answer.locator('xpath=ancestor::*[@data-scrollbar-autohide][1]');
    const initialHeight = await scrollport.evaluate(el => {
      el.style.background = 'repeating-linear-gradient(0deg, rgb(239, 23, 130) 0 4px, rgb(31, 207, 241) 4px 8px)';
      return el.clientHeight;
    });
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

    // Inspect final screenshot pixels, not just the thumbnail strip's CSS:
    // a transparent in-flow strip can still push the conversation out of view.
    const scrollNode = (await scrollport.elementHandle())!;
    const [clip, points, sampleXs] = await strip.evaluate((el, scroll) => {
      const stripBox = el.getBoundingClientRect();
      const regionBox = scroll.getBoundingClientRect();
      const y = Math.floor(stripBox.top + stripBox.height / 2);
      const [first, second] = Array.from(el.querySelectorAll('button:has(img)'), button => button.getBoundingClientRect());
      const points = [
        { x: Math.floor((first.right + second.left) / 2), y },
        { x: Math.floor(stripBox.right - 12), y },
        { x: Math.ceil(regionBox.left + 5), y },
      ];
      const trailingStart = Math.ceil(second.right + 5);
      const trailingEnd = Math.floor(regionBox.right - 6);
      const sampleXs = [...points.map(point => point.x)];
      for (let x = trailingStart; x < trailingEnd; x += 8) sampleXs.push(x);
      return [{ x: Math.ceil(regionBox.left), y: y - 6, width: Math.floor(regionBox.width), height: 12 }, points, sampleXs] as const;
    }, scrollNode);
    const shot = await page.screenshot({ clip, scale: 'css' });
    const visibleColors = await page.evaluate(async ({ png, xs }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${png}`;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const ctx = canvas.getContext('2d')!;
      ctx.drawImage(image, 0, 0);
      return xs.map(x => new Set(Array.from({ length: image.height }, (_, y) =>
        [...ctx.getImageData(x, y, 1, 1).data].join(',')))).map(colors => [...colors]);
    }, { png: shot.toString('base64'), xs: sampleXs.map(x => x - clip.x) });
    for (const colors of visibleColors) {
      expect.soft(colors).toContain('239,23,130,255');
      expect.soft(colors).toContain('31,207,241,255');
    }
    expect.soft(await scrollport.evaluate(el => el.clientHeight)).toBe(initialHeight);

    // Place independent hit targets inside the real conversation with its normal
    // clipping and stacking intact. Never put them above or beside the chat.
    await scrollport.evaluate((el, points) => {
      const rect = el.getBoundingClientRect();
      el.style.position = 'relative';
      points.forEach(({ x, y }, i) => {
        const underlay = document.createElement('button');
        underlay.id = `underlay-${i}`;
        underlay.style.cssText = `position:absolute;left:${x - rect.left - 3}px;top:${y - rect.top + el.scrollTop - 3}px;width:6px;height:6px`;
        underlay.onclick = () => { underlay.dataset.clicked = 'true'; };
        el.append(underlay);
      });
    }, points);
    for (const [i, point] of points.entries()) {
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

    // Clicking through is independent of scrolling through the same empty row.
    await scrollport.evaluate(el => {
      const spacer = document.createElement('div');
      spacer.style.height = '1200px';
      spacer.setAttribute('aria-hidden', 'true');
      el.prepend(spacer);
      el.scrollTop = 300;
    });
    await page.mouse.move(points[1].x, points[1].y);
    await page.mouse.wheel(0, -120);
    await expect.poll(() => scrollport.evaluate(el => el.scrollTop)).toBeLessThan(300);
    await scrollport.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await strip.getByRole('button', { name: '移除 dropped.png' }).click();
    await strip.getByRole('button', { name: '移除 second.png' }).click();
    await expect(strip).toHaveCount(0);
    await expect.poll(() => scrollport.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThanOrEqual(1);
    const atEnd = await scrollport.evaluate(el => el.scrollTop);
    await shell.evaluate((el, base64) => {
      const dataTransfer = new DataTransfer();
      const bytes = Uint8Array.from(atob(base64), ch => ch.charCodeAt(0));
      dataTransfer.items.add(new File([bytes], 'last.png', { type: 'image/png' }));
      el.dispatchEvent(new DragEvent('drop', { dataTransfer, bubbles: true, cancelable: true }));
    }, png);
    await expect(strip.getByRole('button', { name: '预览 last.png' })).toBeVisible();
    await expect.poll(() => scrollport.evaluate(el => el.scrollTop)).toBe(atEnd);
    // The added padding is still scrollable, so the final message can be moved
    // out from behind the thumbnails if the user wants to read it unobstructed.
    expect(await scrollport.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeGreaterThan(40);
  });

  for (const [width, height, expanded] of [[800, 600, true], [320, 300, false]] as const) {
    test(`${renderer}: many thumbnails leave the last line readable at ${width}x${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openComposer(page, renderer, 'many');
      await expect(page.getByText('Synthetic message 1')).toBeAttached();
      const tail = page.getByText('Synthetic message 6', { exact: true });
      const scrollport = tail.locator('xpath=ancestor::*[@data-scrollbar-autohide][1]');
      const originalInput = page.getByPlaceholder(/^输入消息/);
      if (expanded) {
        await originalInput.fill(Array.from({ length: 35 }, (_, i) => `Synthetic draft line ${i}`).join('\n'));
        await page.getByTitle('展开为 Markdown 编辑器').click();
        await expect(page.getByTitle(/^收起编辑器/)).toBeVisible();
      }
      const originalHeight = await scrollport.evaluate(el => el.clientHeight);
      const chooser = page.waitForEvent('filechooser');
      await page.getByTitle('附件 / 图片', { exact: true }).click();
      await (await chooser).setFiles(Array.from({ length: 36 }, (_, i) => ({
        name: `draft-${i + 1}.png`, mimeType: 'image/png', buffer: Buffer.from(png, 'base64'),
      })));
      const strip = page.getByRole('group', { name: '图片附件' });
      await expect(strip.getByRole('button', { name: /^预览 / })).toHaveCount(36);
      const overlay = strip.locator('xpath=ancestor::*[contains(@class,"overflow-y-auto")][1]');
      const metrics = await overlay.evaluate(el => ({ height: el.clientHeight, scrollHeight: el.scrollHeight }));
      expect.soft(metrics.height).toBeGreaterThanOrEqual(24);
      expect.soft(metrics.height).toBeLessThanOrEqual(originalHeight / 2 + 1);
      expect.soft(metrics.scrollHeight).toBeGreaterThan(metrics.height);
      expect.soft(await scrollport.evaluate(el => el.clientHeight)).toBe(originalHeight);
      await scrollport.evaluate(el => { el.scrollTop = el.scrollHeight; });
      const [tailRect, overlayRect, scrollRect] = await Promise.all([tail.boundingBox(), overlay.boundingBox(), scrollport.boundingBox()]);
      expect.soft(tailRect!.y).toBeGreaterThanOrEqual(scrollRect!.y);
      expect.soft(tailRect!.y + tailRect!.height).toBeLessThanOrEqual(overlayRect!.y);
      const first = strip.getByRole('button', { name: '预览 draft-1.png' });
      const firstRect = (await first.boundingBox())!;
      await page.mouse.move(firstRect.x + 12, Math.max(firstRect.y, overlayRect!.y) + 12);
      await page.mouse.wheel(0, 1600);
      await expect.poll(() => overlay.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
      await strip.getByRole('button', { name: '预览 draft-36.png' }).click();
      const dialog = page.getByRole('dialog', { name: '图片预览' });
      await expect(dialog.getByRole('img', { name: 'draft-36.png' })).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(dialog).toBeHidden();
      await strip.getByRole('button', { name: '移除 draft-36.png' }).click();
      await expect(strip.getByRole('button', { name: '预览 draft-36.png' })).toHaveCount(0);
    });
  }

  test(`${renderer}: image inset changes do not move the reading anchor when older history arrives`, async ({ page }) => {
    await page.setViewportSize({ width: 500, height: 420 });
    await openComposer(page, renderer, 'history');
    const anchor = page.getByText('Synthetic message 1', { exact: true });
    const scrollport = anchor.locator('xpath=ancestor::*[@data-scrollbar-autohide][1]');
    await expect(anchor).toBeAttached();
    // First scroll away from the previous pinned state, then bring the history sentinel into view.
    await scrollport.evaluate(async el => {
      el.scrollTop = el.scrollHeight;
      await new Promise(requestAnimationFrame);
      el.scrollTop = 0;
      el.dispatchEvent(new Event('scroll'));
    });
    await expect(page.locator('body')).toHaveAttribute('data-history-requested', 'true');
    const before = (await anchor.boundingBox())!.y;
    const input = page.getByPlaceholder(/^输入消息/);
    await input.evaluate((el, image) => {
      const clipboardData = new DataTransfer();
      const bytes = Uint8Array.from(atob(image), ch => ch.charCodeAt(0));
      clipboardData.items.add(new File([bytes], 'in-flight.png', { type: 'image/png' }));
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData, cancelable: true, bubbles: true }));
    }, png);
    await expect(page.getByRole('button', { name: '预览 in-flight.png' })).toBeVisible();
    expect(Math.abs((await anchor.boundingBox())!.y - before)).toBeLessThanOrEqual(1);
    await page.evaluate(() => window.dispatchEvent(new Event('synthetic:release-history')));
    await expect(page.getByText('Synthetic older first')).toBeAttached();
    await page.evaluate(async () => {
      await new Promise(requestAnimationFrame);
      await new Promise(requestAnimationFrame);
    });
    expect(Math.abs((await anchor.boundingBox())!.y - before)).toBeLessThanOrEqual(1);
  });
}
