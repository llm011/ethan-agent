/**
 * 结果面板用的轻量 Markdown 渲染（纯函数、可单测）。
 *
 * content script 是经典脚本不能 import，构建时靠 `/* @inline * /` 内联进
 * `content/result-panel.ts`（见 vite.config.ts）。
 *
 * 支持：标题、段落、换行、粗体/斜体/删除线、行内代码、代码块、链接/图片、
 * 引用块、分隔线、有序/无序列表（含缩进层级）、表格。
 * 输出带内联样式，不依赖页面 CSS。
 */
export function escapeHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

const CODE_STYLE =
  'background:rgba(127,127,127,0.15);padding:1px 4px;border-radius:3px;font-size:0.92em';

function renderInline(raw: string): string {
  let s = escapeHtml(raw);
  const codes: string[] = [];
  // 行内代码先抽出来，避免里面的 * / [ 被后续规则误伤
  s = s.replace(/`([^`]+)`/g, (_m, code: string) => {
    codes.push(code);
    return '\u0000C' + (codes.length - 1) + '\u0000';
  });
  // 图片与链接（只放行 http/https）
  s = s.replace(/!\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)/g, (_m, alt: string, url: string) =>
    '<img alt="' + alt + '" src="' + url + '" style="max-width:100%;border-radius:6px;margin:6px 0;display:block" />');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, (_m, text: string, url: string) =>
    '<a href="' + url + '" target="_blank" rel="noopener" style="color:#0d9488">' + text + '</a>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/\u0000C(\d+)\u0000/g, (_m, i: string) =>
    '<code style="' + CODE_STYLE + '">' + (codes[Number(i)] ?? '') + '</code>');
  return s;
}

function isTableSeparator(line: string): boolean {
  if (!line.includes('-') || !line.includes('|')) return false;
  const cells = splitRow(line);
  return cells.length > 0 && cells.every(c => /^:?-{2,}:?$/.test(c));
}

function splitRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map(c => c.trim());
}

const LIST_RE = /^(\s*)([-*+•]|\d+[.)])\s+(.*)$/;

function listIndent(indent: string): number {
  return Math.min(4, Math.floor(indent.replace(/\t/g, '  ').length / 2));
}

export function renderMarkdown(md: string): string {
  const lines = (md || '').replace(/\r\n?/g, '\n').split('\n');
  const out: string[] = [];
  let paragraph: string[] = [];
  let quote: string[] = [];
  let codeFence: { lang: string; lines: string[] } | null = null;

  const flushParagraph = () => {
    if (!paragraph.length) return;
    out.push(
      '<p style="margin:6px 0;line-height:1.65">' +
        paragraph.map(renderInline).join('<br>') +
        '</p>',
    );
    paragraph = [];
  };
  const flushQuote = () => {
    if (!quote.length) return;
    out.push(
      '<blockquote style="margin:6px 0;padding:4px 10px;border-left:3px solid rgba(127,127,127,0.35);opacity:0.88">' +
        quote.map(renderInline).join('<br>') +
        '</blockquote>',
    );
    quote = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;

    // 代码块（未闭合时按剩余内容整体渲染，适配流式输出）
    const fence = line.match(/^\s*```\s*([\w+-]*)\s*$/);
    if (codeFence) {
      if (fence) {
        out.push(
          '<pre style="background:rgba(127,127,127,0.12);padding:8px 10px;border-radius:6px;overflow-x:auto;margin:8px 0"><code>' +
            escapeHtml(codeFence.lines.join('\n').trim()) +
            '</code></pre>',
        );
        codeFence = null;
      } else {
        codeFence.lines.push(line);
      }
      continue;
    }
    if (fence) {
      flushParagraph();
      flushQuote();
      codeFence = { lang: fence[1] || '', lines: [] };
      continue;
    }

    if (!line.trim()) {
      flushParagraph();
      flushQuote();
      continue;
    }

    // 引用块
    const quoteMatch = line.match(/^\s*>\s?(.*)$/);
    if (quoteMatch) {
      flushParagraph();
      quote.push(quoteMatch[1]!);
      continue;
    }
    flushQuote();

    // 分隔线
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      flushParagraph();
      out.push('<hr style="border:none;border-top:1px solid rgba(127,127,127,0.2);margin:10px 0">');
      continue;
    }

    // 标题
    const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
    if (heading) {
      flushParagraph();
      const level = heading[1]!.length;
      const size = level <= 1 ? 15 : level === 2 ? 14 : 13;
      out.push(
        '<h' + Math.min(level + 1, 6) + ' style="margin:' + (level <= 2 ? '12px 0 6px' : '10px 0 4px') +
          ';font-size:' + size + 'px;font-weight:600;line-height:1.4">' +
          renderInline(heading[2]!) +
          '</h' + Math.min(level + 1, 6) + '>',
      );
      continue;
    }

    // 表格：当前行含 |，下一行是分隔行
    if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]!)) {
      flushParagraph();
      const header = splitRow(line);
      const rows: string[][] = [];
      let j = i + 2;
      while (j < lines.length && lines[j]!.includes('|') && lines[j]!.trim()) {
        rows.push(splitRow(lines[j]!));
        j++;
      }
      const cell = (tag: string, text: string) =>
        '<' + tag + ' style="padding:5px 8px;border:1px solid rgba(127,127,127,0.2);text-align:left;vertical-align:top">' +
        renderInline(text) +
        '</' + tag + '>';
      out.push(
        '<div style="overflow-x:auto;margin:8px 0"><table style="border-collapse:collapse;width:100%;font-size:12px">' +
          '<thead><tr>' + header.map(h => cell('th', h)).join('') + '</tr></thead>' +
          (rows.length
            ? '<tbody>' +
              rows.map(r => '<tr>' + header.map((_, idx) => cell('td', r[idx] ?? '')).join('') + '</tr>').join('') +
              '</tbody>'
            : '') +
          '</table></div>',
      );
      i = j - 1;
      continue;
    }

    // 列表项（含缩进层级）
    const list = line.match(LIST_RE);
    if (list) {
      flushParagraph();
      const indent = listIndent(list[1]!);
      const marker = list[2]!;
      const ordered = /^\d/.test(marker);
      const pl = 12 + indent * 16;
      const num = ordered ? marker.replace(')', '.') : '•';
      out.push(
        '<div style="display:flex;gap:6px;padding-left:' + pl + 'px;margin:4px 0;line-height:1.6">' +
          '<span style="flex:none;color:#0d9488;font-weight:' + (ordered ? '500' : '400') + '">' + escapeHtml(num) + '</span>' +
          '<span style="flex:1;min-width:0">' + renderInline(list[3]!) + '</span>' +
          '</div>',
      );
      continue;
    }

    paragraph.push(line.trim());
  }

  if (codeFence) {
    out.push(
      '<pre style="background:rgba(127,127,127,0.12);padding:8px 10px;border-radius:6px;overflow-x:auto;margin:8px 0"><code>' +
        escapeHtml(codeFence.lines.join('\n').trim()) +
        '</code></pre>',
    );
  }
  flushParagraph();
  flushQuote();
  return out.join('');
}
