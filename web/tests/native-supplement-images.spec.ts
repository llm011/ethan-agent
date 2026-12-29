import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

// Build both renderers first. The browser serves the builds and synthetic API
// responses by interception; it never needs an Ethan server or Tauri bridge.
test.use({ serviceWorkers: 'block', viewport: { width: 320, height: 630 } });
const root = path.resolve(__dirname, '../..');
// Chromium exposes Web Crypto on loopback; every request remains intercepted.
const origin = 'http://127.0.0.1:8973';

const png = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGN0WNnDwMDAxAAGABFaAXlayXHOAAAAAElFTkSuQmCC';

for (const renderer of ['web', 'desktop'] as const) {
  for (const change of ['address-only', 'token-only', 'all', 'lost-ack'] as const) {
  test(`${renderer}: run-bound supplemental images and text draft isolation (${change})`, async ({ page }) => {
    const build = path.join(root, renderer === 'web' ? 'web/out' : 'desktop/dist');
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || url.pathname.startsWith('/api/')) return route.abort();
      const requestPath = /^\/chat\/(synthetic|other)\/?$/.test(url.pathname) ? '/chat/index.html' : url.pathname;
      const file = path.resolve(build, `.${decodeURIComponent(requestPath).endsWith('/') ? `${requestPath}index.html` : decodeURIComponent(requestPath)}`);
      if (!file.startsWith(`${build}${path.sep}`)) return route.abort();
      const types: Record<string, string> = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
      const body = await readFile(file).catch(() => null);
      return body ? route.fulfill({ body, contentType: types[path.extname(file)] }) : route.fulfill({ status: 404 });
    });
    await page.addInitScript(({ origin, image }) => {
      localStorage.setItem('ethan_token', 'synthetic-token');
      localStorage.setItem('ethan_api_url', origin);
      if (!localStorage.getItem('ethan_server_profiles')) {
        localStorage.setItem('ethan_server_profiles', JSON.stringify([
          { id: 'default', name: 'Fixture profile', url: origin, token: 'synthetic-token' },
          { id: 'other-profile', name: 'Other fixture profile', url: origin, token: 'synthetic-token' },
        ]));
        localStorage.setItem('ethan_active_server_id', 'default');
      }
      const fixture = window as Window & { requests: string[]; finish: (ok: boolean) => void; emit: (event: object) => void };
      const tab = new URL(location.href);
      if (tab.searchParams.has('next-run')) sessionStorage.removeItem('fixture-run-ended');
      const runEnded = () => sessionStorage.getItem('fixture-run-ended') === '1';
      Object.assign(fixture, { documentId: Math.random() });
      fixture.requests = [];
      const fetchAsset = window.fetch.bind(window);
      window.fetch = async (input, options) => {
        const url = new URL(input instanceof Request ? input.url : input, location.origin);
        if (!url.pathname.startsWith('/api/')) return fetchAsset(input, options);
        if (url.origin !== origin) {
          if (options?.method === "POST" || options?.method === "DELETE" || url.pathname.includes("/inject-images/")) {
            fixture.requests.push("unexpected-cross-origin-supplement-write-or-read");
          }
          return Response.json({}, { status: 401 });
        }
        if (url.pathname.includes("/consent/")) { fixture.requests.push("unexpected-consent-write"); return Response.json({ ok: true }); }
        const sessions = [
          { id: 'synthetic', title: 'Synthetic fixture', model: 'fake', created_at: 1, updated_at: 2 },
          { id: 'other', title: 'Other synthetic conversation', model: 'fake', created_at: 1, updated_at: 1 },
        ];
        if (url.pathname.endsWith('/sessions')) return Response.json({ sessions: url.searchParams.has('source') || url.searchParams.has('category') ? [] : sessions });
        if (url.pathname.endsWith('/sessions/other')) return Response.json({
          id: 'other', title: 'Other synthetic conversation', model: 'fake', active_run: false, has_more: false,
          messages: [{ id: 3, role: 'user', content: 'Other synthetic question', created_at: 1 }],
        });
        if (url.pathname.endsWith('/sessions/synthetic')) return Response.json({
          id: 'synthetic', title: 'Synthetic fixture', model: 'fake', active_run: !runEnded() && !location.search.includes("idle"), has_more: false,
          messages: [{ id: 1, role: 'user', content: 'Synthetic question', created_at: 1 }],
        });
        if (url.pathname.endsWith('/chat/synthetic/stream')) {
          const encoder = new TextEncoder();
          let event_id = 0;
          return new Response(new ReadableStream({ start(controller) {
            fixture.emit = (event) => {
              if ('done' in event) sessionStorage.setItem('fixture-run-ended', '1');
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ ...event, event_id: ++event_id, run_id: 'synthetic-run' })}\n\n`));
              if (runEnded()) controller.close();
            };
            fixture.emit({ content: 'Synthetic running answer' });
            fixture.emit({ supplement_images: "synthetic-model-capability" });
          } }), { headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (url.pathname.endsWith('/runs/synthetic-run/inject-images')) {
          const body = JSON.parse(String(options?.body));
          if (body.content === "synthetic lost ack") {
            const id = new Headers(options?.headers).get("X-Supplement-Submission");
            fixture.requests.push(`lost-ack:${id}`);
            throw new TypeError("synthetic dropped response");
          }
          if (new Headers(options?.headers).get('Authorization') !== 'Bearer synthetic-token') return Response.json({}, { status: 401 });
          if (new Headers(options?.headers).get("X-Supplement-Capability") !== "synthetic-model-capability") return Response.json({}, { status: 409 });
          fixture.requests.push(JSON.stringify(body));
          if (body.content === 'synthetic reject') return Response.json({}, { status: 409 });
          const id = `inj_${fixture.requests.length}`;
          fixture.emit({ injected_added: { id, content: "", image_count: body.images.length, image_run_id: 'synthetic-run' } });
          return Response.json({ ok: true, id });
        }
        if (url.pathname.includes('/inject-images/')) {
          if (new Headers(options?.headers).get('Authorization') !== 'Bearer synthetic-token') return Response.json({}, { status: 401 });
          const bytes = Uint8Array.from(atob(image), ch => ch.charCodeAt(0));
          return new Response(bytes, { headers: { 'Content-Type': 'image/png' } });
        }
        if (url.pathname.endsWith('/chat/synthetic/inject')) {
          fixture.requests.push(JSON.parse(String(options?.body)).content);
          return new Promise<Response>(resolve => {
            fixture.finish = (ok) => resolve(Response.json(ok ? { ok: true, id: `inj_${fixture.requests.length}` } : { detail: 'Synthetic response detail: test-response-credential' }, { status: ok ? 200 : 409 }));
          });
        }
        if (url.pathname.endsWith('/health')) return Response.json({ status: 'ok', version: 'test' });
        if (url.pathname.endsWith('/poll')) {
          const active = runEnded() || location.search.includes('idle') ? [] : ['synthetic'];
          return Response.json({ sessions, active_sessions: active, active_sessions_all: active });
        }
        if (url.pathname.endsWith('/models')) return Response.json({ models: [{ id: 'fake', provider: 'synthetic', description: 'Synthetic model', alias: [] }] });
        if (url.pathname.endsWith('/modes')) return Response.json({ modes: [{ key: '', label: '默认' }, { key: 'synthetic', label: 'Fixture mode' }] });
        return Response.json({ ok: true, sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
      };
    }, { origin, image: png });
    await page.goto(`${origin}${renderer === 'web' ? '/chat/synthetic/' : '/#/chat/synthetic'}`);
    await expect(page.getByText('Synthetic running answer')).toBeVisible();
    const composer = page.getByPlaceholder(/^输入消息…/);
    await composer.fill('Unrelated ordinary draft');
    await page.getByRole('button', { name: '补充信息' }).click();
    const supplement = page.getByRole('textbox', { name: '补充信息' });
    await expect(supplement).toBeFocused();
    const selected = (name: string) => ({ name, mimeType: 'image/png', buffer: Buffer.from(png, 'base64') });
    const choose = async (files: ReturnType<typeof selected>[]) => {
      const chooser = page.waitForEvent('filechooser');
      await page.getByRole('button', { name: '添加补充图片' }).click();
      await (await chooser).setFiles(files);
    };
    await choose(Array.from({ length: 5 }, (_, i) => selected(`over-limit-${i}.png`)));
    await expect(page.getByRole('alert').filter({ hasText: '最多添加 4 张' })).toBeVisible();
    await choose([selected('remove.png')]);
    await page.getByRole('button', { name: '移除 remove.png' }).click();
    await expect(page.getByRole('button', { name: '预览 remove.png' })).toHaveCount(0);
    await supplement.evaluate((el, image) => {
      const clipboardData = new DataTransfer();
      clipboardData.items.add(new File([Uint8Array.from(atob(image), c => c.charCodeAt(0))], 'pasted.png', { type: 'image/png' }));
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    }, png);
    const thumbnail = page.getByRole('button', { name: '预览 pasted.png' });
    await expect.poll(() => thumbnail.locator('img').evaluate(img => (img as HTMLImageElement).naturalWidth)).toBe(2);
    await thumbnail.click();
    const dialog = page.getByRole('dialog', { name: '图片预览' });
    await expect(dialog.getByRole('img', { name: 'pasted.png' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await supplement.press('Enter');
    const requestBodies = () => page.evaluate(() => (window as unknown as { requests: string[] }).requests);
    await expect.poll(requestBodies).toEqual([JSON.stringify({ content: '', images: [{ data: png, media_type: 'image/png' }] })]);
    const pendingImage = page.getByRole('button', { name: '预览 补充图片 1' });
    await expect(pendingImage).toBeVisible();
    await page.evaluate(() => {
      const { emit } = window as unknown as { emit: (event: object) => void };
      const identity = { tool: 'progress_note', id: 'model-note', progress_call_id: 'report-call' };
      emit({ ...identity, state: 'start' });
      emit({ ...identity, state: 'done', public_progress: '已核对合成样例' });
    });
    const report = page.getByRole('region', { name: '进展' }).getByText('已核对合成样例');
    await expect(report).toBeVisible();
    await expect(pendingImage).toBeVisible();
    await page.evaluate(() => (window as unknown as { emit: (event: object) => void }).emit({ injected: [], injected_ids: ['inj_1'] }));
    await expect(pendingImage).toHaveCount(0);
    await expect(report).toHaveCount(1);

    await supplement.fill('synthetic caption');
    await choose([selected('caption.png')]);
    await expect(page.getByRole('button', { name: '预览 caption.png' })).toBeVisible();
    await page.getByRole('button', { name: '提交', exact: true }).click();
    await expect.poll(requestBodies).toContain(JSON.stringify({ content: 'synthetic caption', images: [{ data: png, media_type: 'image/png' }] }));
    await expect(supplement).toHaveValue('');
    await supplement.fill('synthetic text only');
    await supplement.press('Enter');
    await expect.poll(requestBodies).toContain('synthetic text only');
    await page.evaluate(() => (window as unknown as { finish: (ok: boolean) => void }).finish(true));
    await expect(supplement).toHaveValue('');

    if (change === "lost-ack") {
      await supplement.fill("synthetic lost ack");
      await choose([selected("uncertain.png")]);
      await supplement.press("Enter");
      await expect(page.getByRole("alert").filter({ hasText: "无法确认" })).toBeVisible();
      await supplement.press("Enter");
      expect((await requestBodies()).filter(body => body.startsWith("lost-ack:"))).toEqual([expect.stringMatching(/^lost-ack:tmp:/)]);
      return;
    }
    await supplement.fill('synthetic reject');
    await choose([selected('rejected.png')]);
    await supplement.press('Enter');
    await expect(page.getByRole('alert').filter({ hasText: '无法补充信息' })).toBeVisible();
    await expect(supplement).toHaveValue('synthetic reject');
    await expect(page.getByRole('button', { name: '预览 rejected.png' })).toBeVisible();
    await expect(composer).toHaveValue('Unrelated ordinary draft');
    const stored = await page.evaluate(() => JSON.stringify([...Object.values(localStorage), ...Object.values(sessionStorage)]));
    expect(stored).not.toContain(png);
    expect(stored).not.toContain('rejected.png');
    expect(stored).not.toContain('synthetic reject');
    await page.evaluate(() => {
      const form = document.querySelector<HTMLTextAreaElement>("textarea[aria-label=\"补充信息\"]")!;
      const button = [...form.parentElement!.querySelectorAll("button")].find(el => el.textContent?.trim() === "提交")!;
      form.dataset.syntheticRace = "armed";
      window.addEventListener("storage", () => button.click(), { capture: true, once: true });
    });
    const requestsBeforeEnd = (await requestBodies()).length;
    // A different tab changes the active account/origin while this tab still owns the old SSE.
    const secondTab = await page.context().newPage();
    await secondTab.route(`${origin}/**`, route => route.fulfill({ body: "synthetic tab", contentType: "text/html" }));
    await secondTab.goto(`${origin}/profile-switch-fixture`);
    await secondTab.evaluate(change => {
      const profiles = JSON.parse(localStorage.getItem("ethan_server_profiles") || "[]");
      if (change === "address-only") {
        profiles.find((item: { id: string }) => item.id === "default").url = "http://different.test";
        localStorage.setItem("ethan_server_profiles", JSON.stringify(profiles));
      } else if (change === "token-only") {
        localStorage.setItem("ethan_token", "synthetic-different");
      } else {
        profiles.push({ id: "changed", name: "Other fixture", url: "http://different.test", token: "synthetic-different" });
        localStorage.setItem("ethan_server_profiles", JSON.stringify(profiles));
        localStorage.setItem("ethan_active_server_id", "changed");
        localStorage.setItem("ethan_api_url", "http://different.test");
        localStorage.setItem("ethan_token", "synthetic-different");
      }
    }, change);
    await expect(supplement).toHaveCount(0);
    await secondTab.close();
    await expect(page.getByRole('button', { name: '预览 rejected.png' })).toHaveCount(0);
    expect((await requestBodies()).length).toBe(requestsBeforeEnd);
  });
}
}
