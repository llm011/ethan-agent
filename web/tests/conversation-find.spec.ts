import { test, expect } from '@playwright/test';

test.use({ serviceWorkers: 'block' });

test('full history, exact navigation, query retention and route isolation', async ({ page }) => {
  const requests: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('ethan_token', 'find-test-token'));
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    let data: unknown = { sessions: [], jobs: [], models: [], modes: [], tasks: [] };
    if (url.pathname.endsWith('/sessions/find-test')) {
      requests.push(url.search);
      const messages = Array.from({ length: 45 }, (_, i) => ({ id: i + 1, role: i % 2 ? 'assistant' : 'user', content: i === 0 ? 'old Needle <img src=x>' : i === 43 ? '**needleMarkdown** [card link](https://example.com)' : i === 44 ? 'recent needle needle' : `message ${i}`, created_at: i + 1, ...(i === 43 ? { tool_steps: [{ tool: 'shell', state: 'done', args: 'needleParam', result_detail: 'needleResult', thought: '**needleThought**' }] } : {}) }));
      data = { id: 'find-test', title: 'Find fixture', model: 'test', messages: url.searchParams.has('limit') ? messages.slice(-30) : messages, has_more: url.searchParams.has('limit') };
    } else if (url.pathname.endsWith('/sessions')) data = { sessions: [], total: 0 };
    else if (url.pathname.endsWith('/models')) data = { models: [{ id: 'test', name: 'Test' }] };
    else if (url.pathname.endsWith('/modes')) data = { modes: [] };
    else if (url.pathname.endsWith('/background-tasks')) data = { tasks: [] };
    else if (url.pathname.endsWith('/poll')) data = { sessions: [], active_sessions: [] };
    else if (url.pathname.endsWith('/auth')) data = { ok: true };
    else if (url.pathname.endsWith('/health')) data = { status: 'ok' };
    await route.fulfill({ json: data });
  });
  await page.goto('/chat/find-test/');
  await expect(page.getByText('recent needle needle')).toBeVisible();
  await page.getByPlaceholder('输入消息… (Enter 发送，Shift+Enter 换行，可直接粘贴图片)').focus();
  await page.keyboard.press('Control+f');
  const input = page.getByLabel('查找对话内容');
  await expect(input).toBeVisible();
  await input.fill('needle');
  await expect(page.getByRole('status').filter({ hasText: '1 / 7' })).toBeVisible();
  expect(requests).toContain('?limit=30');
  expect(requests).toContain('');
  const activeRange = () => page.evaluate(() => {
    const registry = (CSS as unknown as { highlights: Map<string, Iterable<Range>> }).highlights;
    const active = [...registry.entries()].find(([name]) => name.endsWith('-active'));
    const range = active && [...active[1]][0];
    if (!range) return null;
    const rect = range.getBoundingClientRect();
    return { text: range.toString(), top: rect.top, bottom: rect.bottom, height: innerHeight };
  });
  await expect.poll(async () => (await activeRange())?.text).toBe('Needle');
  await expect.poll(async () => { const r = await activeRange(); return !!r && r.top >= 0 && r.bottom <= r.height; }).toBe(true);
  expect(await page.locator('[data-msg-idx="0"] img').count()).toBe(0);
  await page.getByLabel('下一个匹配').click();
  await expect(page.getByRole('status').filter({ hasText: '2 / 7' })).toBeVisible();
  await expect.poll(async () => (await activeRange())?.text).toBe('needle');
  await expect.poll(async () => { const r = await activeRange(); return !!r && r.top >= 0 && r.bottom <= r.height; }).toBe(true);
  await page.getByLabel('下一个匹配').click();
  await expect(page.getByRole('status').filter({ hasText: '3 / 7' })).toBeVisible();
  await expect(page.locator('strong').filter({ hasText: 'needleMarkdown' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'card link' })).toHaveAttribute('href', 'https://example.com');
  await input.fill('needleResult');
  await expect(page.getByRole('status').filter({ hasText: '1 / 1' })).toBeVisible();
  await expect.poll(async () => (await activeRange())?.text).toBe('needleResult');
  await input.fill('needle');
  await page.keyboard.press('Escape');
  await expect(input).toHaveCount(0);
  await page.keyboard.press('Meta+f');
  await expect(input).toHaveValue('needle');
  await page.goto('/memory/');
  await page.keyboard.press('Control+f');
  await expect(page.getByRole('search', { name: '查找当前对话' })).toHaveCount(0);
  expect(errors).toEqual([]);
});
