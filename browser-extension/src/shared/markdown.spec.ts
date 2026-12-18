import { describe, expect, it } from 'vitest';
import { renderMarkdown } from './markdown';

describe('renderMarkdown', () => {
  it('转义 HTML，避免注入', () => {
    const html = renderMarkdown('<img src=x onerror=alert(1)>');
    expect(html).toContain('&lt;img');
    expect(html).not.toContain('<img src=x');
  });

  it('解析缩进的无序列表并保留层级', () => {
    const html = renderMarkdown('- 一级\n  - 二级\n- 另一项');
    expect(html).not.toContain('- 一级');
    expect(html).toContain('•');
    expect(html).toContain('padding-left:12px');
    expect(html).toContain('padding-left:28px');
    expect(html).toContain('一级');
    expect(html).toContain('二级');
  });

  it('有序列表逐项渲染且带间距', () => {
    const html = renderMarkdown('1. 第一条\n2. 第二条\n3. 第三条');
    expect(html.match(/<div style="display:flex/g)).toHaveLength(3);
    expect(html).toContain('margin:4px 0');
    expect(html).toContain('>1.<');
    expect(html).toContain('>2.<');
    expect(html).toContain('>3.<');
  });

  it('行内代码里的星号不被当成强调', () => {
    const html = renderMarkdown('用 `a*b*c` 表示');
    expect(html).toContain('<code');
    expect(html).toContain('a*b*c');
    expect(html).not.toContain('<em>');
  });

  it('粗体、斜体、链接', () => {
    const html = renderMarkdown('**粗体** *斜体* [链接](https://example.com)');
    expect(html).toContain('<strong>粗体</strong>');
    expect(html).toContain('<em>斜体</em>');
    expect(html).toContain('href="https://example.com"');
  });

  it('标题、引用、分隔线', () => {
    const html = renderMarkdown('## 小标题\n\n> 引用内容\n\n---');
    expect(html).toContain('font-size:14px');
    expect(html).toContain('<blockquote');
    expect(html).toContain('<hr');
  });

  it('代码块与未闭合代码块', () => {
    expect(renderMarkdown('```js\nconst a = 1;\n```')).toContain('const a = 1;');
    expect(renderMarkdown('```\nconst b = 2;')).toContain('const b = 2;');
  });

  it('表格', () => {
    const html = renderMarkdown('| A | B |\n| --- | --- |\n| 1 | 2 |');
    expect(html).toContain('<table');
    expect(html).toContain('<th');
    expect(html).toContain('>1<');
  });
});
