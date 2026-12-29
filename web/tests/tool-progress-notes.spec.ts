import { expect, test } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

// Build Web and Desktop first. All requests are intercepted; no Ethan server,
// Tauri bridge, dotenv file or real session is needed.
test.use({ serviceWorkers: 'block', viewport: { width: 390, height: 680 } });
const root = path.resolve(__dirname, '../..');
const origin = 'http://127.0.0.1:8973';
// Match the native formatter's 200-code-point preview plus ellipsis, including
// an astral character so a JavaScript UTF-16 length check would be incorrect.
const sourceNote = '已检查样例中的所有项目并核对关键记录🙂。'.repeat(12) + '仅来源正文可见的尾部';
const longNote = Array.from(sourceNote).slice(0, 200).join('') + '…';

for (const renderer of ['web', 'desktop'] as const) {
  test(`${renderer}: ordered public progress with two-line disclosure and scroll following`, async ({ page }) => {
    const build = path.join(root, renderer === 'web' ? 'web/out' : 'desktop/dist');
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || url.pathname.startsWith('/api/')) return route.abort();
      const requestPath = url.pathname === '/chat/fixture/' ? '/chat/index.html' : url.pathname;
      const file = path.resolve(build, `.${requestPath.endsWith('/') ? `${requestPath}index.html` : requestPath}`);
      if (!file.startsWith(`${build}${path.sep}`)) return route.abort();
      const types: Record<string, string> = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css' };
      const body = await readFile(file).catch(() => null);
      return body ? route.fulfill({ body, contentType: types[path.extname(file)] }) : route.fulfill({ status: 404 });
    });
    await page.addInitScript((origin) => {
      localStorage.setItem('ethan_token', 'fixture-token');
      localStorage.setItem('ethan-theme', 'dark');
      localStorage.setItem('ethan_api_url', origin);
      localStorage.setItem('ethan_server_profiles', JSON.stringify([
        { id: 'default', url: origin, name: 'Fixture', token: 'fixture-token' },
      ]));
      localStorage.setItem('ethan_active_server_id', 'default');
      const fixture = window as Window & { emit: (event: object) => void; copied: string };
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: async (value: string) => { fixture.copied = value; } },
      });
      const fetchAsset = window.fetch.bind(window);
      window.fetch = async (input, options) => {
        const url = new URL(input instanceof Request ? input.url : input, location.origin);
        if (!url.pathname.startsWith('/api/')) return fetchAsset(input, options);
        const session = { id: 'fixture', title: 'Synthetic run', model: 'fake', created_at: 1, updated_at: 2 };
        if (url.pathname === '/api/sessions') return Response.json({ sessions: [session], total: 1 });
        if (url.pathname === '/api/sessions/fixture') return Response.json({
          ...session, active_run: true, has_more: false,
          messages: Array.from({ length: 24 }, (_, i) => ({
            id: i + 1, role: i % 2 ? 'user' : 'assistant', content: `Earlier fixture message ${i + 1}`, created_at: i + 1,
            ...(i === 20 && { tool_steps: [
              { tool: 'shell', state: 'done', id: 'historical-a', intent: '读取示例', entity_type: 'system', args: 'PRIVATE_HISTORY_ARGS' },
              { tool: 'shell', state: 'error', id: 'historical-b', intent: '核对示例', entity_type: 'system', result_detail: 'PRIVATE_HISTORY_FAILURE' },
              { tool: 'shell', state: 'done', id: 'historical-c', entity_type: 'system', args: 'PRIVATE_HISTORY_ARGS', thought: 'PRIVATE_HISTORY_THOUGHT', result_detail: 'PRIVATE_HISTORY_OUTPUT' },
            ] }),
          })),
        });
        if (url.pathname === '/api/chat/fixture/stream') {
          let event_id = 0;
          const encoder = new TextEncoder();
          return new Response(new ReadableStream({ start(controller) {
            fixture.emit = (event) => {
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ ...event, event_id: ++event_id, run_id: 'fixture-run' })}\n\n`));
              if ('done' in event && event.done === true) controller.close();
            };
            fixture.emit({ thinking: true, reasoning: 'PRIVATE_REASONING', trace: 'PRIVATE_TRACE', system_prompt: 'PRIVATE_SYSTEM' });
          } }), { headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (url.pathname.endsWith('/tool-raw')) return Response.json({ result: 'Final shell output' });
        if (url.pathname === '/api/health') return Response.json({ status: 'ok', version: 'test' });
        if (url.pathname === '/api/poll') return Response.json({ sessions: [session], active_sessions: ['fixture'], active_sessions_all: ['fixture'] });
        if (url.pathname === '/api/models') return Response.json({ models: [{ id: 'fake', provider: 'fixture', alias: [] }] });
        return Response.json({ ok: true, sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
      };
    }, origin);

    await page.goto(`${origin}${renderer === 'web' ? '/chat/fixture/' : '/#/chat/fixture'}`);
    await expect(page.locator('html')).toHaveClass(/\bdark\b/);
    await expect(page.getByTitle('停止生成')).toBeVisible();

    await page.waitForFunction(() => typeof (window as unknown as { emit: unknown }).emit === 'function');
    const emit = (event: object) => page.evaluate(value => (window as unknown as { emit: (event: object) => void }).emit(value), event);
    const notes = page.locator('[data-tool-progress-note]');
    const noteTexts = notes.locator('p');
    const scroll = page.locator('[data-scrollbar-autohide]').filter({ has: page.locator('[data-msg-idx]') });
    const bottomGap = () => scroll.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);

    // Pre-tool assistant prose may already belong to the legacy 思考 detail.
    await emit({ content: 'PRIVATE_ASSOCIATED_THOUGHT' });
    await expect(page.getByText('PRIVATE_ASSOCIATED_THOUGHT', { exact: true })).toBeVisible();
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);
    await emit({ tool: 'shell', state: 'start', id: 'shell', args: 'command=PRIVATE_ARGS', intent: '检查样例', entity_type: 'system', thought: 'PRIVATE_TOOL_THOUGHT' });
    await expect(noteTexts).toHaveText(['检查样例']);
    await expect(notes.first().getByRole('button')).toHaveCount(0);
    await expect(page.getByText('检查样例', { exact: true })).toHaveCount(1);
    await expect(page.getByTitle('终止此工具')).toBeVisible();
    await emit({ id: 'shell', tool_output: 'Live shell output' });
    await expect(page.getByText('Live shell output', { exact: true })).toBeVisible();

    // Move away from the tail before the next public report arrives.
    await scroll.evaluate(el => { el.scrollTop = el.scrollHeight - el.clientHeight - 320; });
    await expect(page.getByTitle('滚动到底部并跟随')).toBeVisible();
    const readPosition = await scroll.evaluate(el => el.scrollTop);
    await emit({ tool: 'progress_note', state: 'start', id: 'note', args: 'text=PRIVATE_NOTE_INPUT' });
    await expect(noteTexts).toHaveText(['检查样例', '汇报进展…']);
    await emit({ tool: 'progress_note', state: 'done', id: 'note', result_preview: longNote, result_detail: sourceNote });
    await expect(noteTexts).toHaveText(['检查样例', longNote]);
    await expect.poll(() => scroll.evaluate(el => el.scrollTop)).toBe(readPosition);
    await expect.poll(bottomGap).toBeGreaterThan(250);
    await page.getByTitle('滚动到底部并跟随').click();

    const long = notes.nth(1);
    const para = long.locator('p');
    const toggle = long.getByRole('button', { name: '展开进展说明' });
    const truncationNotice = long.getByText('已到来源预览上限，后续内容可能已截断', { exact: true });
    await expect(truncationNotice).toBeVisible();
    await expect(toggle).toHaveAccessibleDescription('已到来源预览上限，后续内容可能已截断');
    const lines = () => para.evaluate(el => {
      const css = getComputedStyle(el);
      return { height: el.clientHeight, full: el.scrollHeight, line: parseFloat(css.lineHeight), clamp: css.webkitLineClamp, inline: el.scrollWidth - el.clientWidth };
    });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    const compact = await lines();
    expect(compact.clamp).toBe('2');
    expect(compact.height).toBe(2 * compact.line);
    expect(compact.full).toBeGreaterThan(compact.height);
    expect(compact.inline).toBe(0);
    const lineBox = (await para.boundingBox())!;
    const buttonBox = (await toggle.boundingBox())!;
    expect(buttonBox.y).toBeGreaterThanOrEqual(lineBox.y + compact.line - 1);
    expect(buttonBox.x).toBeGreaterThanOrEqual(lineBox.x + lineBox.width);
    expect(buttonBox.width).toBeLessThanOrEqual(24);
    await toggle.hover();
    await expect(toggle).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    const secondLineY = lineBox.y + compact.line * 1.5;
    await page.mouse.move(lineBox.x + 5, secondLineY);
    await page.mouse.down();
    await page.mouse.move(lineBox.x + lineBox.width * 0.55, secondLineY, { steps: 5 });
    await page.mouse.up();
    const selection = await para.evaluate(el => {
      const selected = window.getSelection();
      return { text: selected?.toString() || '', inParagraph: el.contains(selected?.anchorNode ?? null) };
    });
    expect(selection.inParagraph).toBe(true);
    expect(selection.text.length).toBeGreaterThan(1);
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await toggle.click();
    const collapse = long.getByRole('button', { name: '收起进展说明' });
    await expect(collapse).toHaveAttribute('aria-expanded', 'true');
    expect((await lines()).height).toBeGreaterThan(compact.height);
    await expect(truncationNotice).toBeVisible();
    await expect(para).toHaveText(longNote);
    await expect(page.getByText(/仅来源正文可见的尾部/)).toHaveCount(0);
    await expect(collapse).toBeFocused();
    await page.keyboard.press('Space');
    await expect(toggle).toBeFocused();
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(await toggle.evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).boxShadow !== 'none')).toBe(true);
    await page.keyboard.press('Enter');
    await expect(collapse).toHaveAttribute('aria-expanded', 'true');
    await collapse.click();

    // A pinned reader follows the next public report through the same message scroller.
    await scroll.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(page.getByTitle('滚动到底部并跟随')).toHaveCount(0);
    await emit({ tool: 'progress_note', state: 'start', id: 'tail' });
    await expect(noteTexts).toHaveText(['检查样例', longNote, '汇报进展…']);
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);
    // A legacy success only carries a preview. A literal ellipsis on a short
    // report is not a source truncation marker; no preview gets a fixed status.
    await emit({ tool: 'progress_note', state: 'done', id: 'tail', result_preview: '已完成核对…' });
    await expect(noteTexts).toHaveText(['检查样例', longNote, '已完成核对…']);
    // Under 201 code points despite exceeding 201 UTF-16 units.
    const legacyPreview = '样例🙂'.repeat(60) + '接下来核对…';
    await emit({ tool: 'progress_note', state: 'start', id: 'legacy' });
    await emit({ tool: 'progress_note', state: 'done', id: 'legacy', result_preview: legacyPreview });
    await expect(noteTexts).toHaveText(['检查样例', longNote, '已完成核对…', legacyPreview]);
    const legacy = notes.filter({ hasText: legacyPreview });
    await legacy.getByRole('button', { name: '展开进展说明' }).click();
    await expect(legacy.getByText('仅显示来源提供的进展预览', { exact: true })).toBeVisible();
    await legacy.getByRole('button', { name: '收起进展说明' }).click();
    await emit({ tool: 'progress_note', state: 'start', id: 'missing' });
    await emit({ tool: 'progress_note', state: 'done', id: 'missing', result_detail: 'PRIVATE_NOTE_DETAIL' });
    await emit({ tool: 'progress_note', state: 'start', id: 'failure', args: 'PRIVATE_FAILED_ARGS' });
    await emit({ tool: 'progress_note', state: 'error', id: 'failure', result_preview: longNote + 'PRIVATE_ERROR' });
    await emit({ tool: 'shell', state: 'done', id: 'shell', result_preview: longNote, result_detail: 'Final shell output' });
    await expect(noteTexts).toHaveText(['检查样例', longNote, '已完成核对…', legacyPreview, '已汇报进展', '进展汇报失败']);
    await expect(page.getByText('已到来源预览上限，后续内容可能已截断', { exact: true })).toHaveCount(1);
    await expect(notes.filter({ hasText: /PRIVATE_|[Ll]ive shell output|Final shell output/ })).toHaveCount(0);
    await expect(page.getByText(/PRIVATE_REASONING|PRIVATE_TRACE|PRIVATE_SYSTEM|PRIVATE_TOOL_THOUGHT|PRIVATE_NOTE_INPUT|PRIVATE_NOTE_DETAIL|PRIVATE_FAILED_ARGS|PRIVATE_ERROR/)).toHaveCount(0);
    await expect(page.getByText('Live shell output', { exact: true })).toHaveCount(0);
    await expect(page.getByTitle('终止此工具')).toHaveCount(0);
    await page.getByRole('button', { name: '详情', exact: true }).click();
    const output = page.locator('pre').filter({ hasText: 'Final shell output' });
    await expect(output).toBeVisible();
    await expect(output).toHaveCSS('background-color', 'rgb(40, 44, 52)');
    await expect(page.getByText('思考', { exact: true })).toBeVisible();
    await expect(page.getByText('PRIVATE_ASSOCIATED_THOUGHT', { exact: true })).toHaveCount(1);
    await expect(notes.filter({ hasText: 'PRIVATE_ASSOCIATED_THOUGHT' })).toHaveCount(0);
    await page.getByTitle('复制', { exact: true }).click();
    await expect.poll(() => page.evaluate(() => (window as unknown as { copied: string }).copied)).toBe('Final shell output');

    const history = page.locator('[data-msg-idx]').filter({ hasText: 'Earlier fixture message 21' });
    const historyHeader = history.getByRole('button', { name: /^3 actions/ });
    const firstCall = history.getByRole('button', { name: /1.*shell/ });
    const secondCall = history.getByRole('button', { name: /2.*shell/ });
    await expect(historyHeader).toHaveAttribute('aria-expanded', 'false');
    await expect(firstCall).toHaveAttribute('title', '#1 shell: 读取示例');
    await expect(secondCall).toHaveAttribute('title', '#2 shell: 核对示例');
    await expect(history.getByTitle('#3 shell', { exact: true })).toBeVisible();
    await expect(history.locator('[title*="PRIVATE_HISTORY"]')).toHaveCount(0);
    await expect(history.getByText(/PRIVATE_HISTORY/)).toHaveCount(0);
    await historyHeader.click();
    await expect(firstCall).toHaveAttribute('title', '#1 shell');
    await expect(secondCall).toHaveAttribute('title', '#2 shell');
    await expect(history.getByText('读取示例', { exact: true })).toHaveCount(1);
    await expect(history.locator('[data-tool-progress-note] p')).toHaveText(['读取示例', '核对示例']);
    await history.getByRole('button', { name: '收起操作列表' }).click();
    await expect(firstCall).toHaveAttribute('title', '#1 shell: 读取示例');
    for (const call of [firstCall, firstCall, secondCall]) {
      await call.click();
      await expect(historyHeader).toHaveAttribute('aria-expanded', 'true');
      await historyHeader.click();
      await expect(historyHeader).toHaveAttribute('aria-expanded', 'false');
    }
    await expect(secondCall).toHaveAttribute('title', '#2 shell: 核对示例');
  });
}
