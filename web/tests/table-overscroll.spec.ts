import { test, expect } from '@playwright/test';
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';

// Run after both builds. Tests the production CSS, without a backend or Tauri bridge.
const root = path.resolve(__dirname, '../..');
function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const file = path.join(dir, entry.name);
    return entry.isDirectory() ? cssFiles(file) : entry.name.endsWith('.css') ? [file] : [];
  });
}

for (const frontend of ['web', 'desktop'] as const) {
  for (const theme of ['theme-qingwa', 'theme-warm', 'theme-paper', 'theme-mist', 'dark']) {
    test(`${frontend}: ${theme} table scroll axes and backgrounds`, async ({ page }, testInfo) => {
      const dir = path.join(root, frontend === 'web' ? 'web/out/_next/static' : 'desktop/dist/assets');
      const files = cssFiles(dir);
      expect(files.length).toBeGreaterThan(0);
      await page.setContent(`<div class="${theme}">
        <div id="vertical" style="height:260px;width:420px;overflow-y:auto">
          <div class="prose" style="width:400px;padding:10px">
            <div class="table-wrapper"><table>
              <thead><tr>${Array.from({ length: 12 }, (_, i) => `<th>Wide column ${i}</th>`).join('')}</tr></thead>
              <tbody>${Array.from({ length: 3 }, (_, row) => `<tr>${Array.from({ length: 12 }, (_, col) => `<td>Cell ${row}:${col}</td>`).join('')}</tr>`).join('')}</tbody>
            </table></div>
            <div style="height:1200px">Vertical conversation continues</div>
          </div>
        </div>
        <div id="mix" style="background:color-mix(in oklch,var(--background) 94%,var(--primary))"></div>
        <div id="stripe" style="background:color-mix(in oklch,var(--primary) 6%,var(--background))"></div>
        <div id="header" style="background:color-mix(in oklch,var(--primary) 12%,var(--background))"></div>
      </div>`);
      for (const file of files) await page.addStyleTag({ content: readFileSync(file, 'utf8') });
      await page.mouse.move(700, 500); // Do not activate row hover during background assertions.
      const wrapper = page.locator('.table-wrapper');
      const state = await wrapper.evaluate(el => {
        const css = getComputedStyle(el);
        const bg = (selector: string) => getComputedStyle(document.querySelector(selector)!).backgroundColor;
        return {
          x: css.overscrollBehaviorX, y: css.overscrollBehaviorY,
          overflowX: css.overflowX, overflowY: css.overflowY,
          background: css.backgroundColor, expectedBackground: bg('#mix'),
          odd: bg('tbody tr:first-child td'), even: bg('tbody tr:nth-child(2) td'),
          expectedStripe: bg('#stripe'), header: bg('thead th'), expectedHeader: bg('#header'),
          clientWidth: el.clientWidth, scrollWidth: el.scrollWidth,
        };
      });
      expect(state.x).toBe('none');
      expect(state.y).toBe('auto');
      expect(state.overflowX).toBe('auto');
      expect(state.overflowY).toBe('hidden');
      expect(state.scrollWidth).toBeGreaterThan(state.clientWidth);
      expect(state.background).toBe(state.expectedBackground);
      expect(state.background).not.toBe('rgba(0, 0, 0, 0)');
      expect(state.odd).toBe('rgba(0, 0, 0, 0)');
      expect(state.even).toBe(state.expectedStripe);
      expect(state.header).toBe(state.expectedHeader);

      await wrapper.evaluate(el => { el.scrollLeft = 120; });
      expect(await wrapper.evaluate(el => el.scrollLeft)).toBe(120);
      await wrapper.evaluate(el => { el.scrollLeft = 0; });
      await wrapper.hover();
      await page.mouse.wheel(240, 0);
      await expect.poll(() => wrapper.evaluate(el => el.scrollLeft)).toBeGreaterThan(0);
      await wrapper.evaluate(el => { el.scrollLeft = el.scrollWidth; });
      expect(await wrapper.evaluate(el => el.scrollLeft)).toBe(state.scrollWidth - state.clientWidth);
      await page.mouse.wheel(800, 0);
      expect(await page.locator('#vertical').evaluate(el => el.scrollLeft)).toBe(0);
      await wrapper.evaluate(el => { el.scrollLeft = -100; });
      expect(await wrapper.evaluate(el => el.scrollLeft)).toBe(0);
      await page.mouse.wheel(-800, 0);
      await page.mouse.wheel(0, 180);
      await expect.poll(() => page.locator('#vertical').evaluate(el => el.scrollTop)).toBeGreaterThan(0);
      await page.locator('#vertical').evaluate(el => { el.scrollTop = 0; });
      await page.mouse.move(700, 500);
      await testInfo.attach('scroll-state', { body: JSON.stringify(state, null, 2), contentType: 'application/json' });
      await testInfo.attach('table', { body: await page.locator('#vertical').screenshot(), contentType: 'image/png' });
    });
  }
}
