import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

// Build both renderers first. The browser serves the builds and synthetic API
// responses by interception; it never needs an Ethan server or Tauri bridge.
test.use({ serviceWorkers: 'block', viewport: { width: 420, height: 630 } });
const root = path.resolve(__dirname, '../..');
// Chromium exposes Web Crypto on loopback; every request remains intercepted.
const origin = 'http://127.0.0.1:8973';

for (const renderer of ['web', 'desktop'] as const) {
  test(`${renderer}: supplement text focus and keyboard contract`, async ({ page }) => {
    const build = path.join(root, renderer === 'web' ? 'web/out' : 'desktop/dist');
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || url.pathname.startsWith('/api/')) return route.abort();
      const requestPath = /^\/chat\/(synthetic|other)\/?$/.test(url.pathname) ? '/chat/index.html' : url.pathname;
      const file = path.resolve(build, `.${requestPath.endsWith('/') ? `${requestPath}index.html` : requestPath}`);
      if (!file.startsWith(`${build}${path.sep}`)) return route.abort();
      const types: Record<string, string> = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' };
      const body = await readFile(file).catch(() => null);
      return body ? route.fulfill({ body, contentType: types[path.extname(file)] }) : route.fulfill({ status: 404 });
    });
    await page.addInitScript((origin) => {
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
      // Hold only the idle autofocus timer so the focus race is reproducible.
      const schedule = window.setTimeout.bind(window);
      const held = new Set<number>();
      window.setTimeout = (callback, delay, ...args) => {
        if (delay === 50 && String(callback).includes('.focus(')) {
          const timer = schedule(callback, 2_000, ...args);
          held.add(timer);
          return timer;
        }
        return schedule(callback, delay, ...args);
      };
      const cancel = window.clearTimeout.bind(window);
      window.clearTimeout = (id) => { if (id !== undefined) held.delete(id); return cancel(id); };
      Object.assign(fixture, { pendingAutofocus: () => held.size });
      const fetchAsset = window.fetch.bind(window);
      window.fetch = async (input, options) => {
        const url = new URL(input instanceof Request ? input.url : input, location.origin);
        if (!url.pathname.startsWith('/api/')) return fetchAsset(input, options);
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
          } }), { headers: { 'Content-Type': 'text/event-stream' } });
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
    }, origin);
    await page.goto(`${origin}${renderer === 'web' ? '/chat/synthetic/' : '/#/chat/synthetic'}`);
    await expect(page.getByText('Synthetic running answer')).toBeVisible();
    const composer = page.getByPlaceholder(/^输入消息…/);
    const chip = page.getByRole('button', { name: '补充信息' });
    await expect(page.getByTitle('停止生成')).toBeVisible();
    await chip.press('Enter');
    const supplement = page.getByPlaceholder(/^补充一些信息/);
    await expect(supplement).toBeFocused();
    expect(await page.evaluate(() => (window as unknown as { pendingAutofocus: () => number }).pendingAutofocus())).toBe(0);
    const themeAndField = (el: Element) => {
      const style = getComputedStyle(el);
      const sample = document.createElement('span');
      el.parentElement!.append(sample);
      sample.style.color = 'var(--foreground)';
      const foreground = getComputedStyle(sample).color;
      sample.style.color = 'var(--muted-foreground)';
      const muted = getComputedStyle(sample).color;
      sample.remove();
      return {
        color: style.color, foreground, muted, placeholder: getComputedStyle(el, '::placeholder').color,
        border: style.borderBottomWidth, radius: style.borderRadius, outline: style.outlineStyle,
        shadow: style.boxShadow,
        outerOutline: getComputedStyle(el.closest('.rounded-lg, .rounded-2xl')!).outlineStyle,
        outerWidth: getComputedStyle(el.closest('.rounded-lg, .rounded-2xl')!).outlineWidth,
        background: style.backgroundColor,
      };
    };
    const requests = () => page.evaluate(() => (window as unknown as { requests: string[] }).requests);
    const finish = (ok: boolean) => page.evaluate((result) => (window as unknown as { finish: (ok: boolean) => void }).finish(result), ok);
    const emit = (event: object) => page.evaluate((value) => (window as unknown as { emit: (value: object) => void }).emit(value), event);
    const assertField = async (input: typeof supplement, focused: boolean) => {
      await expect.poll(async () => {
        const { color, foreground } = await input.evaluate(themeAndField);
        return color === foreground;
      }).toBe(true);
      const state = await input.evaluate(themeAndField);
      expect(state.placeholder).toBe(state.muted);
      expect(state.color).not.toBe(state.placeholder);
      expect(state.border).toBe('0px');
      expect(state.radius).toBe('0px');
      expect(state.outline).toBe('none');
      expect(state.shadow).not.toMatch(/0px 0px 0px [1-9]\d*px/);
      await expect.poll(async () => (await input.evaluate(themeAndField)).outerOutline).toBe(focused ? 'solid' : 'none');
      if (focused) expect((await input.evaluate(themeAndField)).outerWidth).toBe('2px');
      expect(state.background).toBe('rgba(0, 0, 0, 0)');
    };
    const dark = (enabled: boolean) => page.evaluate((dark) => document.documentElement.classList.toggle('dark', dark), enabled);
    for (const isDark of [false, true]) {
      await dark(isDark);
      await supplement.click();
      await assertField(supplement, true);
      await assertField(composer, false);
      await composer.click();
      await assertField(supplement, false);
      await assertField(composer, true);
    }
    await expect(page.getByTitle('停止生成')).toBeVisible();
    await expect(page.getByTitle('附件 / 图片')).toBeDisabled();
    await expect(page.getByRole('combobox')).toHaveCount(2);
    await expect(page.getByRole('combobox').first()).toBeDisabled();
    await supplement.focus();
    await page.keyboard.insertText('   ');
    await page.keyboard.press('Enter');
    expect(await requests()).toEqual([]);
    await page.keyboard.press('ControlOrMeta+A');
    await page.keyboard.insertText('Synthetic first');
    await page.keyboard.press('Shift+Enter');
    await page.keyboard.insertText('Synthetic second');
    const draft = 'Synthetic first\nSynthetic second';
    await expect(supplement).toHaveValue(draft);
    // Exercise DOM IME event variants without needing an OS input-source installation.
    const uncancelled = await supplement.evaluate(el => [
      new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }),
      new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229, bubbles: true, cancelable: true }),
    ].map(event => el.dispatchEvent(event)));
    expect(uncancelled).toEqual([true, true]);
    expect(await requests()).toEqual([]);
    await emit({ content: ' — synthetic update' });
    await expect(page.getByText(/synthetic update/)).toBeVisible();
    await expect(supplement).toBeFocused();
    await expect(supplement).toHaveValue(draft);

    const submit = page.getByRole('button', { name: '提交', exact: true });
    await submit.focus();
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual([draft]);
    await expect(supplement).toHaveJSProperty('readOnly', true);
    await expect(submit).toBeFocused();
    await expect(submit).toHaveAttribute('aria-disabled', 'true');
    expect(await submit.evaluate(el => el.matches(':focus-visible'))).toBe(true);
    await page.keyboard.press('Enter');
    await page.keyboard.insertText('ignored while pending');
    expect(await requests()).toEqual([draft]);
    await expect(supplement).toHaveValue(draft);
    await finish(false);
    await expect(page.getByRole('alert').filter({ hasText: '当前没有进行中的任务，无法补充信息' })).toBeVisible();
    await expect(supplement).toHaveValue(draft);
    await expect(submit).toBeFocused();
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual([draft, draft]);
    await finish(true);
    await expect(supplement).toHaveValue('');
    await expect(submit).toBeFocused();
    await supplement.focus();

    const collapse = page.getByRole('button', { name: '收起', exact: true });
    const closingDraft = '  Keep this draft\n  ';
    await page.keyboard.insertText(closingDraft);
    await collapse.focus();
    await page.keyboard.press('Enter');
    await chip.focus();
    await page.keyboard.press('Enter');
    await expect(supplement).toHaveValue(closingDraft);
    await expect(supplement).toBeFocused();

    await composer.focus();
    await page.keyboard.insertText('Independent normal draft');
    await supplement.focus();
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual([draft, draft, 'Keep this draft']);
    await emit({ done: true, message_id: 2 });
    await expect(page.getByTitle('排队发送', { exact: true })).toHaveCount(0);
    await expect(supplement).toHaveCount(0);
    await finish(false);
    await expect(page.getByRole('alert').filter({ hasText: '当前没有进行中的任务，无法补充信息' })).toBeVisible();
    const recovered = page.getByRole('textbox', { name: '未发送的补充信息草稿' });
    await expect(recovered).toHaveValue(closingDraft);
    const storedRecovery = await page.evaluate(() => Object.entries(sessionStorage).filter(([key]) => key.startsWith('ethan:rejected-supplements:')));
    expect(storedRecovery).toHaveLength(1);
    expect(storedRecovery[0][0]).toMatch(/^ethan:rejected-supplements:v2:[a-f0-9]{64}$/);
    expect(storedRecovery[0][1]).not.toContain('test-response-credential');
    expect(JSON.parse(storedRecovery[0][1])).toEqual([{ id: expect.any(String), draft: closingDraft, failure: 'run-ended' }]);
    await expect(composer).toHaveValue('Independent normal draft');
    await page.getByRole('button', { name: '选中草稿' }).press('Enter');
    await expect(recovered).toBeFocused();
    expect(await recovered.evaluate((el: HTMLTextAreaElement) => el.value.slice(el.selectionStart, el.selectionEnd))).toBe(closingDraft);
    expect(await requests()).toEqual([draft, draft, 'Keep this draft']);

    const documentId = () => page.evaluate(() => (window as unknown as { documentId: number }).documentId);
    const firstDocument = await documentId();
    async function clickSession(title: string) {
      const row = page.getByRole('group', { name: `会话：${title}（按 Enter 打开）` }).first();
      if (!(await row.isVisible())) await page.getByRole('button', { name: 'Open menu' }).click();
      await row.click();
    }
    await clickSession('Other synthetic conversation');
    await expect(page.getByText('Other synthetic question')).toBeVisible();
    await expect(recovered).toHaveCount(0);
    await expect(composer).toHaveValue('');
    if (renderer === 'web') expect(await documentId()).not.toBe(firstDocument);
    await clickSession('Synthetic fixture');
    await expect(recovered).toHaveValue(closingDraft);
    await expect(composer).toHaveValue('Independent normal draft');

    // A fresh run in the same session, with a distinct submission identity.
    await page.goto(renderer === 'web' ? `${origin}/chat/synthetic/?next-run` : `${origin}/?next-run#/chat/synthetic`);
    await expect(page.getByText('Synthetic running answer')).toBeVisible();
    await chip.press('Enter');
    // Even identical text is unrelated when entered in a new editor.
    await page.keyboard.insertText(closingDraft);
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual(['Keep this draft']);
    await finish(true);
    await expect(supplement).toHaveValue('');
    await page.keyboard.insertText('Second independent failure');
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual(['Keep this draft', 'Second independent failure']);
    await finish(false);
    await expect(supplement).toHaveJSProperty('readOnly', false);
    await page.keyboard.press('ControlOrMeta+A');
    await page.keyboard.insertText('Edited into a new submission');
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual(['Keep this draft', 'Second independent failure', 'Edited into a new submission']);
    await finish(true);
    await expect(supplement).toHaveValue('');
    await emit({ done: true, message_id: 4 });
    await expect(supplement).toHaveCount(0);
    const earlier = page.getByRole('group', { name: '未发送的补充草稿' }).first();
    const later = page.getByRole('group', { name: '未发送的补充草稿' }).last();
    await expect(recovered).toHaveCount(2);
    await expect(earlier.getByRole('textbox')).toHaveValue(closingDraft);
    await expect(later.getByRole('textbox')).toHaveValue('Second independent failure');

    // Simulate a different configured profile at the same endpoint and session ID.
    await page.evaluate(() => localStorage.setItem('ethan_active_server_id', 'other-profile'));
    const idleRoute = renderer === 'web' ? `${origin}/chat/synthetic/?idle` : `${origin}/?idle#/chat/synthetic`;
    await page.goto(idleRoute);
    await expect(page.getByText('Synthetic question')).toBeVisible();
    await expect(recovered).toHaveCount(0);
    await page.evaluate(() => localStorage.setItem('ethan_active_server_id', 'default'));
    await page.reload();
    await expect(recovered).toHaveCount(2);
    await expect(composer).toHaveValue('Independent normal draft');
    await later.getByRole('button', { name: '丢弃草稿' }).press('Enter');
    await expect(recovered).toHaveValue(closingDraft);
    await earlier.getByRole('button', { name: '丢弃草稿' }).press('Enter');
    await expect(recovered).toHaveCount(0);
    expect(await requests()).toHaveLength(0);

    // Fail only recovery writes so the mock SSE and other app storage still behave normally.
    await page.goto(renderer === 'web' ? `${origin}/chat/synthetic/?next-run` : `${origin}/?next-run#/chat/synthetic`);
    await expect(page.getByText('Synthetic running answer')).toBeVisible();
    await page.evaluate(() => {
      const write = Storage.prototype.setItem;
      Storage.prototype.setItem = function (key, value) {
        if (this === sessionStorage && key.startsWith('ethan:rejected-supplements:')) {
          throw new DOMException('Synthetic storage rejection', 'QuotaExceededError');
        }
        return write.call(this, key, value);
      };
    });
    await chip.press('Enter');
    await page.keyboard.insertText('Memory only draft');
    await page.keyboard.press('Enter');
    await expect.poll(requests).toEqual(['Memory only draft']);
    await finish(false);
    const warning = '草稿仅保留在当前页面，请在刷新或离开页面前复制。';
    await expect(page.getByRole('status').filter({ hasText: warning })).toBeVisible();
    await expect(recovered).toHaveValue('Memory only draft');
    await emit({ done: true, message_id: 5 });
    await expect(page.getByRole('status').filter({ hasText: warning })).toBeVisible();
    await expect(recovered).toHaveValue('Memory only draft');
    expect(await page.evaluate(() => Object.keys(sessionStorage).some(key => key.startsWith('ethan:rejected-supplements:')))).toBe(false);

    await page.goto(renderer === 'web' ? `${origin}/chat/synthetic/?idle` : `${origin}/?idle#/chat/synthetic`);
    await expect(composer).toBeVisible();
    await expect(recovered).toHaveCount(0);
    await expect(page.getByRole('status').filter({ hasText: warning })).toHaveCount(0);
    for (const isDark of [false, true]) {
      await dark(isDark);
      await composer.click();
      await assertField(composer, true);
      await page.getByTitle('展开为 Markdown 编辑器').focus();
      await expect(composer).not.toBeFocused();
      await assertField(composer, false);
    }
    await expect(page.getByTitle('附件 / 图片')).toBeEnabled();
    await expect(page.getByTitle('停止生成')).toHaveCount(0);
    const models = page.getByRole('combobox').first();
    await models.press('Enter');
    await expect(page.getByRole('listbox')).toBeVisible();
    await page.keyboard.press('Escape');
    const modes = page.getByRole('combobox').last();
    await modes.press('Enter');
    await expect(page.getByRole('option', { name: 'Fixture mode' })).toBeVisible();
    await page.keyboard.press('Escape');
    const openEditor = page.getByTitle('展开为 Markdown 编辑器');
    await openEditor.press('Enter');
    const editor = page.getByRole('textbox', { name: '编辑消息' });
    await expect(editor).toBeVisible();
    const toolbar = page.getByRole('toolbar', { name: 'Markdown 格式' });
    expect(await toolbar.evaluate(el => el.parentElement!.style.maxHeight)).toBe('50vh');
    await page.getByTitle(/^收起编辑器/).press('Enter');
    await composer.focus();
    await page.keyboard.insertText('Synthetic normal draft');
    await expect(page.getByTitle('发送', { exact: true })).toBeEnabled();
  });
}
