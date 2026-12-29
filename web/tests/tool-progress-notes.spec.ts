import { expect, test, type Page } from '@playwright/test';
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

async function routeFixtureBuild(page: Page, renderer: "web" | "desktop") {
  const build = path.join(root, renderer === 'web' ? 'web/out' : 'desktop/dist');
  await page.routeWebSocket('**/*', socket => socket.close());
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin || url.pathname.startsWith('/api/')) return route.abort();
    const requestPath = url.pathname === '/chat/fixture/' ? '/chat/index.html' : url.pathname;
    const decodedPath = decodeURIComponent(requestPath);
    const file = path.resolve(build, `.${decodedPath.endsWith('/') ? `${decodedPath}index.html` : decodedPath}`);
    if (!file.startsWith(`${build}${path.sep}`)) return route.abort();
    const types: Record<string, string> = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css' };
    const body = await readFile(file).catch(() => null);
    return body ? route.fulfill({ body, contentType: types[path.extname(file)] }) : route.fulfill({ status: 404 });
  });
}

for (const renderer of ['web', 'desktop'] as const) {
  test(`${renderer}: ordered public progress with two-line disclosure and scroll following`, async ({ page }) => {
    await routeFixtureBuild(page, renderer);
    await page.addInitScript((origin) => {
      localStorage.setItem('ethan_token', 'fixture-token');
      localStorage.setItem('ethan-theme', 'dark');
      localStorage.setItem('ethan_api_url', origin);
      localStorage.setItem('ethan_server_profiles', JSON.stringify([
        { id: 'default', url: origin, name: 'Fixture', token: 'fixture-token' },
      ]));
      localStorage.setItem('ethan_active_server_id', 'default');
      const fixture = window as Window & {
        emit: (event: object) => void;
        drop: () => void;
        replay: { cursor: string | null; runId: string | null } | undefined;
        toolRawIndex?: string | null;
        copied: string;
      };
      let eventId = 0;
      let activeRun = true;
      const frames: Uint8Array[] = [];
      const encoder = new TextEncoder();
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
          ...session, active_run: activeRun, has_more: false,
          messages: Array.from({ length: 24 }, (_, i) => ({
            id: i + 1, role: i % 2 ? 'user' : 'assistant', content: i === 22 ? '' : `Earlier fixture message ${i + 1}`, created_at: i + 1,
            ...(i === 18 && { tool_steps: [
              { tool: 'progress_note', state: 'done', id: 'old', result_preview: 'PRIVATE_OLD_UNATTESTED', thought: 'PRIVATE_OLD_THOUGHT' },
              { tool: 'progress_note', state: 'done', id: 'bad-one', progress_call_id: 'bad-dup', public_progress: 'PRIVATE_DUPLICATE_HISTORY_A' },
              { tool: 'progress_note', state: 'done', id: 'bad-two', progress_call_id: 'bad-dup', public_progress: 'PRIVATE_DUPLICATE_HISTORY_B' },
            ] }),
            ...(i === 20 && { tool_steps: [
              { tool: 'shell', state: 'done', id: 'historical-a', intent: '读取示例', entity_type: 'system', args: 'PRIVATE_HISTORY_ARGS' },
              { tool: 'progress_note', state: 'done', id: 'historical-note-a', progress_call_id: 'historic-a', public_progress: '历史阶段一', result_preview: 'PRIVATE_HISTORY_GENERIC_A', entity_type: 'system', result_detail: 'PRIVATE_HISTORY_NOTE_DETAIL' },
              { tool: 'shell', state: 'error', id: 'historical-b', intent: '核对示例', entity_type: 'system', result_detail: 'PRIVATE_HISTORY_FAILURE' },
              { tool: 'progress_note', state: 'error', id: 'historical-note-error', result_preview: 'PRIVATE_HISTORY_FAILED_NOTE', entity_type: 'system' },
              { tool: 'shell', state: 'done', entity_type: 'system', args: 'PRIVATE_HISTORY_ARGS', thought: 'PRIVATE_HISTORY_THOUGHT', result_detail: 'PRIVATE_HISTORY_OUTPUT' },
              { tool: 'progress_note', state: 'done', id: 'historical-note-b', progress_call_id: 'historic-b', public_progress: '历史阶段二' },
            ] }),
            ...(i === 22 && { tool_steps: [
              { tool: 'progress_note', state: 'done', id: 'historical-only', progress_call_id: 'historic-only', public_progress: '暂未形成最终结果' },
            ] }),
          })),
        });
        if (url.pathname === '/api/chat/fixture/stream') {
          const cursor = new Headers(options?.headers).get('Last-Event-ID');
          return new Response(new ReadableStream({ start(controller) {
            fixture.emit = event => {
              const frame = encoder.encode(`id: ${++eventId}\ndata: ${JSON.stringify({ run_id: 'fixture-run', ...event })}\n\n`);
              frames.push(frame);
              controller.enqueue(frame);
              if ('done' in event && event.done === true) {
                activeRun = false;
                controller.close();
              }
            };
            fixture.drop = () => controller.close();
            if (cursor === null) {
              fixture.emit({ thinking: true, reasoning: 'PRIVATE_REASONING', trace: 'PRIVATE_TRACE', system_prompt: 'PRIVATE_SYSTEM' });
            } else {
              fixture.replay = { cursor, runId: url.searchParams.get('run_id') };
              // Deliberately replay an already-processed start and completion.
              for (const frame of frames.slice(-2)) controller.enqueue(frame);
            }
          } }), { headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (url.pathname.endsWith('/tool-raw')) {
          fixture.toolRawIndex = url.searchParams.get('index');
          return Response.json({ result: 'Final shell output' });
        }
        if (url.pathname === '/api/health') return Response.json({ status: 'ok', version: 'test' });
        if (url.pathname === '/api/poll') {
          const active = activeRun ? ['fixture'] : [];
          return Response.json({ sessions: [session], active_sessions: active, active_sessions_all: active });
        }
        if (url.pathname === '/api/models') return Response.json({ models: [{ id: 'fake', provider: 'fixture', alias: [] }] });
        return Response.json({ ok: true, sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
      };
    }, origin);

    await page.goto(`${origin}${renderer === 'web' ? '/chat/fixture/' : '/#/chat/fixture'}`);
    await expect(page.locator('html')).toHaveClass(/\bdark\b/);
    await expect(page.getByTitle('停止生成')).toBeVisible();

    await page.waitForFunction(() => typeof (window as unknown as { emit: unknown }).emit === 'function');
    const emit = (event: object) => page.evaluate(value => (window as unknown as { emit: (event: object) => void }).emit(value), event);
    const liveReply = page.locator('[data-msg-idx]').last();
    const progress = liveReply.getByRole('region', { name: '进展' });
    const notes = progress.locator('[data-tool-progress-note]');
    const noteTexts = notes.locator('p');
    const scroll = page.locator('[data-scrollbar-autohide]').filter({ has: page.locator('[data-msg-idx]') });
    const bottomGap = () => scroll.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight);
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);

    // Pre-tool assistant prose may already belong to the legacy 思考 detail.
    await emit({ content: 'PRIVATE_ASSOCIATED_THOUGHT' });
    await expect(page.getByText('PRIVATE_ASSOCIATED_THOUGHT', { exact: true })).toBeVisible();
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);
    await emit({ tool: 'shell', state: 'start', id: 'shell', args: 'command=PRIVATE_ARGS', intent: '检查样例', entity_type: 'system', thought: 'PRIVATE_TOOL_THOUGHT' });
    await expect(notes).toHaveCount(0);
    const shellIntent = page.getByText('· 检查样例', { exact: true });
    await expect(shellIntent).toHaveCount(1);
    await expect(shellIntent.locator('..').getByText('shell', { exact: true })).toBeVisible();
    await expect(page.getByTitle('终止此工具')).toBeVisible();
    await emit({ id: 'shell', tool_output: true, output: 'Live shell output' });
    await expect(page.getByText('Live shell output', { exact: true })).toBeVisible();

    const noteEvent = (id: string, state: string, extra = {}, call = `call-${id}`) =>
      emit({ tool: 'progress_note', id, state, progress_call_id: call, ...extra });

    // Move away from the tail before the next public report arrives.
    await scroll.evaluate(el => { el.scrollTop = el.scrollHeight - el.clientHeight - 320; });
    await expect(page.getByTitle('滚动到底部并跟随')).toBeVisible();
    const readPosition = await scroll.evaluate(el => el.scrollTop);
    await noteEvent('note', 'start', { args: 'text=PRIVATE_NOTE_INPUT' });
    // A mismatched ordinary result cannot finish the running report, even with the same call ID.
    await emit({ tool: 'shell', state: 'done', id: 'note', result_preview: 'PRIVATE_WRONG_TOOL_PREVIEW', result_detail: 'Final shell output' });
    await expect(page.getByText('PRIVATE_WRONG_TOOL_PREVIEW', { exact: true })).toBeVisible();
    await expect(progress).toHaveCount(0);
    await noteEvent('note', 'done', { public_progress: longNote, result_preview: 'PRIVATE_GENERIC_NOTE', result_detail: sourceNote });
    await expect(noteTexts).toHaveText([longNote]);
    await expect(notes.first()).toHaveCSS('border-left-width', '1px');
    const liveHeader = liveReply.getByRole('button', { name: /^1 action\b/ });
    await expect(liveHeader).toHaveAttribute('aria-expanded', 'true');
    await expect(liveHeader).not.toContainText('progress_note');
    await expect(liveHeader.locator('..').locator('[data-tool-progress-note]')).toHaveCount(0);
    await expect(liveReply.getByText(longNote, { exact: true })).toHaveCount(1);
    await expect.poll(() => scroll.evaluate(el => el.scrollTop)).toBe(readPosition);
    await expect.poll(bottomGap).toBeGreaterThan(250);
    await page.getByTitle('滚动到底部并跟随').click();

    const long = notes.first();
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
    await noteEvent('tail', 'start');
    // Under 201 code points despite exceeding 201 UTF-16 units.
    const legacyPreview = '样例🙂'.repeat(60) + '接下来核对…';
    await noteEvent('legacy', 'start');
    await noteEvent('legacy', 'done', { public_progress: legacyPreview });
    await expect(noteTexts).toHaveText([longNote, legacyPreview]);
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);
    await page.evaluate(() => (window as Window & { drop: () => void }).drop());
    await expect.poll(() => page.evaluate(() => (window as Window & { replay?: object }).replay)).toEqual({ cursor: '10', runId: 'fixture-run' });
    // These are distinct SSE frames, not replays of the same SSE ID.
    await noteEvent('legacy', 'done', { public_progress: 'PRIVATE_DUPLICATE' });
    await noteEvent('tail', 'done', { public_progress: 'PRIVATE_WRONG_RUN', run_id: 'other-run' });
    await noteEvent('other-id', 'done', { public_progress: 'PRIVATE_WRONG_CALL' }, 'call-tail');
    await emit({ tool: 'progress_note', id: 'tail', state: 'done', result_preview: 'PRIVATE_LEGACY' });
    // This earlier call completes after replay. The display uses input step order.
    await noteEvent('tail', 'done', { public_progress: '已完成核对…' });
    await expect(noteTexts).toHaveText([longNote, '已完成核对…', legacyPreview]);
    await expect.poll(bottomGap).toBeLessThanOrEqual(1);
    const legacy = notes.filter({ hasText: legacyPreview });
    await legacy.getByRole('button', { name: '展开进展说明' }).click();
    await expect(legacy.getByText('仅显示来源提供的进展预览', { exact: true })).toBeVisible();
    await legacy.getByRole('button', { name: '收起进展说明' }).click();
    await noteEvent('missing', 'start');
    await noteEvent('missing', 'done', { public_progress: '   ', result_preview: 'PRIVATE_GENERIC_MISSING', result_detail: 'PRIVATE_NOTE_DETAIL' });
    await noteEvent('failure', 'start', { args: 'PRIVATE_FAILED_ARGS' });
    await noteEvent('failure', 'error', { public_progress: 'PRIVATE_ERROR' });
    await noteEvent('cancelled', 'start');
    await noteEvent('cancelled', 'cancelled', { public_progress: 'PRIVATE_CANCELLED' });
    // A later dispatch may reuse the provider ID but must use a new server identity.
    await noteEvent('tail', 'start', {}, 'call-next-round');
    await noteEvent('tail', 'done', { public_progress: 'PRIVATE_LATE_PREVIOUS_ROUND' });
    await noteEvent('tail', 'done', { public_progress: '已完成核对…' }, 'call-next-round');
    const completedReports = [longNote, '已完成核对…', legacyPreview, '已完成核对…'];
    await expect(noteTexts).toHaveText(completedReports);
    await expect(liveReply.getByText('已到来源预览上限，后续内容可能已截断', { exact: true })).toHaveCount(1);
    const finalText = '合成的最终结果';
    await emit({ content: finalText });
    await emit({ done: true, message_id: 25 });
    await expect(page.getByTitle('停止生成')).toHaveCount(0);
    await expect(liveHeader).toHaveAttribute('aria-expanded', 'false');
    await expect(noteTexts).toHaveText(completedReports);
    await expect.poll(() => progress.evaluate(el => {
      const precedingText = el.previousElementSibling?.textContent || '';
      return precedingText.includes('合成的最终结果');
    })).toBe(true);
    await liveHeader.click();
    await expect(noteTexts).toHaveText(completedReports);
    await expect(liveReply.getByText(longNote, { exact: true })).toHaveCount(1);
    await expect(notes.filter({ hasText: /PRIVATE_|[Ll]ive shell output|Final shell output/ })).toHaveCount(0);
    await expect(page.getByText(/PRIVATE_REASONING|PRIVATE_TRACE|PRIVATE_SYSTEM|PRIVATE_TOOL_THOUGHT|PRIVATE_NOTE_INPUT|PRIVATE_NOTE_DETAIL|PRIVATE_FAILED_ARGS|PRIVATE_CANCELLED|PRIVATE_ERROR/)).toHaveCount(0);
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

    const oldHistory = page.locator('[data-msg-idx]').filter({ hasText: 'Earlier fixture message 19' });
    await expect(oldHistory).toHaveCount(1);
    await expect(oldHistory.getByRole('region', { name: '进展' })).toHaveCount(0);
    await expect(page.getByText(/PRIVATE_OLD|PRIVATE_GENERIC|PRIVATE_DUPLICATE|PRIVATE_WRONG_RUN|PRIVATE_WRONG_CALL|PRIVATE_LEGACY|PRIVATE_LATE_PREVIOUS_ROUND/)).toHaveCount(0);

    const history = page.locator('[data-msg-idx]').filter({ hasText: 'Earlier fixture message 21' });
    const historyHeader = history.getByRole('button', { name: /^3 actions/ });
    const firstCall = history.getByRole('button', { name: /1.*shell/ });
    const secondCall = history.getByRole('button', { name: /2.*shell/ });
    await expect(historyHeader).toHaveAttribute('aria-expanded', 'false');
    const historyProgress = history.getByRole('region', { name: '进展' });
    const historicalNotes = historyProgress.locator('[data-tool-progress-note] p');
    await expect(historicalNotes).toHaveText(['历史阶段一', '历史阶段二']);
    await expect(history.getByText('历史阶段一', { exact: true })).toHaveCount(1);
    const reportOnly = page.locator('[data-msg-idx]').filter({ hasText: '暂未形成最终结果' });
    await expect(reportOnly.getByRole('region', { name: '进展' })).toBeVisible();
    await expect(reportOnly.getByRole('button', { name: /actions/ })).toHaveCount(0);
    await expect(firstCall).toHaveAttribute('title', '#1 shell: 读取示例');
    await expect(secondCall).toHaveAttribute('title', '#2 shell: 核对示例');
    await expect(history.getByTitle('#3 shell', { exact: true })).toBeVisible();
    await expect(history.locator('[title*="PRIVATE_HISTORY"]')).toHaveCount(0);
    await expect(history.getByText(/PRIVATE_HISTORY/)).toHaveCount(0);
    const timeline = historyHeader.locator('..');
    await expect(timeline).toHaveCSS('border-top-width', '0px');
    await historyHeader.focus();
    await historyHeader.press('Enter');
    await expect(historyHeader).toHaveAttribute('aria-expanded', 'true');
    expect(await historyHeader.evaluate(el => el.matches(':focus-visible') && getComputedStyle(el).boxShadow !== 'none')).toBe(true);
    await expect(firstCall).toHaveAttribute('title', '#1 shell');
    await expect(secondCall).toHaveAttribute('title', '#2 shell');
    for (const intent of ['读取示例', '核对示例']) {
      const inline = history.getByText(`· ${intent}`, { exact: true });
      await expect(inline).toHaveCount(1);
      await expect(inline.locator('..').getByText('shell', { exact: true })).toBeVisible();
      await expect(history.getByText(intent, { exact: true })).toHaveCount(0);
    }
    await expect(timeline.locator('[data-tool-progress-note]')).toHaveCount(0);
    await expect(historicalNotes).toHaveText(['历史阶段一', '历史阶段二']);
    await expect(history.getByText('历史阶段一', { exact: true })).toHaveCount(1);
    await expect(timeline.getByText(/PRIVATE_HISTORY_(THOUGHT|OUTPUT|FAILURE)/)).toHaveCount(0);
    await history.getByRole('button', { name: '收起操作列表' }).click();
    await expect(firstCall).toHaveAttribute('title', '#1 shell: 读取示例');
    for (const call of [firstCall, firstCall, secondCall]) {
      await call.click();
      await expect(historyHeader).toHaveAttribute('aria-expanded', 'true');
      await historyHeader.click();
      await expect(historyHeader).toHaveAttribute('aria-expanded', 'false');
    }
    await expect(secondCall).toHaveAttribute('title', '#2 shell: 核对示例');
    await expect(history.getByRole('button', { name: /progress_note/ })).toHaveCount(0);
    await history.getByTitle('#3 shell', { exact: true }).click();
    await expect(timeline.getByText('PRIVATE_HISTORY_OUTPUT', { exact: true })).toBeVisible();
    await expect(historyProgress.getByText(/PRIVATE_HISTORY/)).toHaveCount(0);
    // Legacy shell step has no call ID: the raw result request needs its original index (4), not action index (2).
    await timeline.getByTitle('复制', { exact: true }).last().click();
    await expect.poll(() => page.evaluate(() => (window as Window & { toolRawIndex?: string }).toolRawIndex)).toBe('4');
  });
}

for (const renderer of ['web', 'desktop'] as const) {
  for (const scenario of ['no-terminal', 'legacy-terminal'] as const) {
    test(`${renderer}: an unmarked progress start delimits prose (${scenario})`, async ({ page }) => {
      await routeFixtureBuild(page, renderer);
      const before = '合成工具前文字';
      const parts = ['合成最终', '答复'];
      await page.addInitScript(({ origin, before, parts }) => {
        const fixture = window as Window & {
          push: (seq: number, payload: object, run?: string) => void;
          drop: () => void;
          resumeRequests: (string | null)[][];
        };
        fixture.resumeRequests = [];
        localStorage.setItem('ethan_token', 'fixture-token');
        localStorage.setItem('ethan_api_url', origin);
        localStorage.setItem('ethan_server_profiles', JSON.stringify([
          { id: 'default', url: origin, name: 'Fixture', token: 'fixture-token' },
        ]));
        localStorage.setItem('ethan_active_server_id', 'default');
        const originalFetch = window.fetch.bind(window);
        window.fetch = async (input, options) => {
          const url = new URL(input instanceof Request ? input.url : input, location.origin);
          if (!url.pathname.startsWith('/api/')) return originalFetch(input, options);
          const session = { id: 'fixture', title: 'Boundary fixture', model: 'fake', created_at: 1, updated_at: 2 };
          const ended = sessionStorage.getItem('boundary-fixture-ended') === '1';
          if (url.pathname === '/api/sessions') return Response.json({ sessions: [session], total: 1 });
          if (url.pathname === '/api/sessions/fixture') return Response.json({
            ...session, active_run: !ended, has_more: false,
            messages: [{ id: 1, role: 'user', content: '合成问句', created_at: 1 }, ...(ended ? [{
              id: 2, role: 'assistant', content: parts.join(''), created_at: 2,
              tool_steps: [{ id: 'reused', tool: 'progress_note', state: 'running', thought: '', result_preview: '' }],
            }] : [])],
          });
          if (url.pathname === '/api/chat/fixture/stream') {
            const cursor = new Headers(options?.headers).get('Last-Event-ID');
            const encoder = new TextEncoder();
            return new Response(new ReadableStream({ start(controller) {
              fixture.push = (seq, payload, run = 'boundary-run') => {
                controller.enqueue(encoder.encode(`id: ${seq}\ndata: ${JSON.stringify({ run_id: run, ...payload })}\n\n`));
                if ('done' in payload && payload.done === true) {
                  sessionStorage.setItem('boundary-fixture-ended', '1');
                  controller.close();
                }
              };
              fixture.drop = () => controller.close();
              if (cursor === null) fixture.push(1, { content: before });
              else {
                fixture.resumeRequests.push([cursor, url.searchParams.get('run_id')]);
                fixture.push(2, { tool: 'progress_note', state: 'start', id: 'reused' });
                fixture.push(301, { tool: 'progress_note', state: 'start', id: 'foreign' }, 'foreign-run');
                fixture.push(7, { content: parts[1] });
              }
            } }), { headers: { 'Content-Type': 'text/event-stream' } });
          }
          if (url.pathname === '/api/health') return Response.json({ status: 'ok' });
          if (url.pathname === '/api/poll') {
            const active = ended ? [] : ['fixture'];
            return Response.json({ sessions: [session], active_sessions: active, active_sessions_all: active });
          }
          return Response.json({ ok: true, sessions: [], models: [], modes: [], jobs: [], tasks: [], runs: [] });
        };
      }, { origin, before, parts });

      await page.goto(`${origin}${renderer === 'web' ? '/chat/fixture/' : '/#/chat/fixture'}`);
      await expect(page.getByText(before, { exact: true })).toBeVisible();
      await page.evaluate(({ scenario, head }) => {
        const { push } = window as Window & { push: (seq: number, payload: object, run?: string) => void };
        const start = { tool: 'progress_note', state: 'start', id: 'reused' };
        // Distinct accepted starts may share an ambiguous legacy tool ID.
        push(2, start);
        push(3, { content: '合成两次调用之间的文字' });
        push(4, start);
        push(5, { content: head });
        push(4, start); // Replay on the initial subscription, not a new call.
        if (scenario === 'legacy-terminal') {
          push(6, { ...start, state: 'done', result_preview: '仅用于测试的旧工具结果' });
        }
        push(300, { ...start, progress_call_id: 'foreign-call' }, 'foreign-run');
        push(302, { content: '仅用于测试的异轮正文' }, 'foreign-run');
      }, { scenario, head: parts[0] });
      await expect(page.getByText(parts[0], { exact: true })).toBeVisible();
      await expect(page.getByText(before, { exact: true })).toHaveCount(0);
      await expect(page.getByText('合成两次调用之间的文字', { exact: true })).toHaveCount(0);
      await page.evaluate(() => (window as Window & { drop: () => void }).drop());
      await expect.poll(() => page.evaluate(() => (window as Window & { resumeRequests: string[][] }).resumeRequests))
        .toEqual([[scenario === 'legacy-terminal' ? '6' : '5', 'boundary-run']]);
      const answer = page.getByText(parts.join(''), { exact: true });
      await expect(answer).toBeVisible();
      await page.evaluate(() => (window as Window & { push: (seq: number, payload: object) => void })
        .push(8, { done: true, message_id: 2 }));
      await expect(page.getByTitle('停止生成')).toHaveCount(0);
      await expect(answer).toBeVisible();
      await expect(page.getByRole('region', { name: '进展' })).toHaveCount(0);
      await expect(page.getByText(/异轮正文|旧工具结果|工具前文字|两次调用之间/)).toHaveCount(0);
      const streamed = await answer.textContent();
      await page.reload();
      await expect(answer).toHaveText(streamed!);
      await expect(page.getByRole('region', { name: '进展' })).toHaveCount(0);
    });
  }
}
