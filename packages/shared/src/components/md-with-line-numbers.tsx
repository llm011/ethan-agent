import { useMemo, type ReactNode } from "react";
import { Marked, type Tokens } from "marked";

// 只把双波浪线 `~~text~~` 当删除线；单波浪线在中文区间写法（1~2、10~20）里很常见。
// 独立实现，避免为这一个组件把 tiptap 整包拉进来。
function createMarkedInstance() {
  const instance = new Marked({ gfm: true, breaks: false });
  instance.use({
    tokenizer: {
      del(src: string, maskedSrc: string, prevChar?: string): Tokens.Del | undefined {
        if (!src.startsWith("~~")) return undefined;
        const proto = Object.getPrototypeOf(this) as {
          del?: (this: unknown, s: string, m: string, p?: string) => Tokens.Del | undefined;
        };
        return proto.del?.call(this, src, maskedSrc, prevChar);
      },
    },
  });
  return instance;
}

let markedInstance: Marked | null = null;
function getMarked(): Marked {
  if (!markedInstance) markedInstance = createMarkedInstance();
  return markedInstance;
}

// 与 share-markdown-format.ts 保持一致；本地复制一份避免引入 tiptap 依赖。
function isSafeMarkdownLink(href: string): boolean {
  const clean = href.trim();
  if (/[\u0000- \u007f]/.test(clean) || clean.startsWith("//")) return false;
  const scheme = /^([a-z][a-z\d+.-]*):/i.exec(clean)?.[1]?.toLowerCase();
  return !scheme || ["http", "https", "mailto"].includes(scheme);
}

interface Tok {
  type: string;
  raw: string;
  text?: string;
  tokens?: Tok[];
  href?: string;
  title?: string | null;
  depth?: number;
}

function inlineTokens(m: Marked, text: string): Tok[] {
  const tokens = m.Lexer.lexInline(text, m.defaults) as unknown as Tok[];
  // 任何解析偏差都退回纯文本，保证源行文本不丢失。
  if (tokens.map((t) => t.raw).join("") !== text) return [{ type: "text", raw: text, text }];
  return tokens;
}

function renderInlineNodes(m: Marked, tokens: Tok[]): ReactNode {
  return tokens.map((t, i) => {
    switch (t.type) {
      case "text":
      case "escape":
        if (t.tokens && t.tokens.length) return <span key={i}>{renderInlineNodes(m, t.tokens)}</span>;
        return <span key={i}>{t.text ?? t.raw}</span>;
      case "strong":
        return <strong key={i}>{t.tokens ? renderInlineNodes(m, t.tokens) : t.text ?? t.raw}</strong>;
      case "em":
        return <em key={i}>{t.tokens ? renderInlineNodes(m, t.tokens) : t.text ?? t.raw}</em>;
      case "del":
        return <del key={i}>{t.tokens ? renderInlineNodes(m, t.tokens) : t.text ?? t.raw}</del>;
      case "codespan":
        return (
          <code key={i} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.9em] before:content-none after:content-none">
            {t.text ?? t.raw}
          </code>
        );
      case "link": {
        const href = typeof t.href === "string" ? t.href : "";
        if (!href || !isSafeMarkdownLink(href)) return <span key={i}>{t.raw}</span>;
        const external = /^(?:https?:|mailto:)/i.test(href.trim());
        return (
          <a
            key={i}
            href={href}
            title={t.title ?? undefined}
            className="underline underline-offset-2"
            {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
          >
            {t.tokens ? renderInlineNodes(m, t.tokens) : t.text ?? href}
          </a>
        );
      }
      case "image":
        return <span key={i}>{t.text || t.raw}</span>;
      case "br":
        return <br key={i} />;
      case "html":
        if (/^<br\s*\/?>$/i.test(t.raw.trim())) return <br key={i} />;
        return <span key={i}>{t.raw}</span>;
      case "checkbox":
        return <span key={i}>{t.raw}</span>;
      default:
        return <span key={i}>{t.raw}</span>;
    }
  });
}

function renderInline(m: Marked, text: string): ReactNode {
  return renderInlineNodes(m, inlineTokens(m, text));
}

interface Row {
  no: number;
  text: string;
  block: Tok | null;
}

function splitTableCells(line: string): string[] {
  const cells: string[] = [];
  let cur = "";
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === "\\" && line[i + 1] === "|") {
      cur += "\\|";
      i++;
      continue;
    }
    if (ch === "|") {
      cells.push(cur);
      cur = "";
      continue;
    }
    cur += ch;
  }
  cells.push(cur);
  return cells;
}

const TABLE_SEPARATOR_RE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const LIST_MARKER_RE = /^(\s*)([-*+]|\d+[.)])(\s+)/;
const HEADING_RE = /^(#{1,6})\s+/;

const HEADING_CLASS: Record<number, string> = {
  1: "text-[1.3em] font-semibold",
  2: "text-[1.18em] font-semibold",
  3: "text-[1.05em] font-semibold",
  4: "font-semibold",
  5: "font-semibold",
  6: "font-semibold",
};

function renderRowContent(m: Marked, row: Row): ReactNode {
  const { text, block } = row;
  if (text === "") return <span>{"\u00A0"}</span>;
  const type = block?.type ?? "";

  switch (type) {
    case "paragraph":
      return renderInline(m, text);
    case "heading": {
      const match = HEADING_RE.exec(text);
      const depth = block?.depth ?? (match ? match[1].length : 1);
      const body = match ? text.slice(match[0].length) : text;
      return <span className={HEADING_CLASS[depth] ?? "font-semibold"}>{renderInline(m, body)}</span>;
    }
    case "blockquote": {
      const body = text.replace(/^\s*>\s?/, "");
      return (
        <span className="block border-l-2 border-border pl-3 text-muted-foreground">
          {body ? renderInline(m, body) : "\u00A0"}
        </span>
      );
    }
    case "list": {
      const match = LIST_MARKER_RE.exec(text);
      if (!match) return renderInline(m, text);
      const indent = match[1];
      const marker = match[2];
      const rest = text.slice(match[0].length);
      return (
        <span>
          <span>{indent}</span>
          <span className="text-muted-foreground">{marker}</span>
          <span>{match[3]}</span>
          {renderInline(m, rest)}
        </span>
      );
    }
    case "table": {
      if (TABLE_SEPARATOR_RE.test(text)) {
        return <span className="text-muted-foreground">{text}</span>;
      }
      const cells = splitTableCells(text);
      return (
        <span>
          {cells.map((cell, i) => (
            <span key={i}>
              {renderInline(m, cell)}
              {i < cells.length - 1 && <span className="text-muted-foreground">|</span>}
            </span>
          ))}
        </span>
      );
    }
    case "code":
      return <span className="font-mono text-[0.95em]">{text}</span>;
    case "html":
    case "hr":
    case "def":
    case "space":
    default:
      return <span>{text === "" ? "\u00A0" : text}</span>;
  }
}

export interface MarkdownWithLineNumbersProps {
  content: string;
  startLine?: number;
  className?: string;
}

/**
 * 按源行渲染 Markdown，并为每一行（含空行、表格分隔行、引用行）显示行号。
 * 行数、行序与 content 的源文本严格一一对应，不会像普通 Markdown 渲染那样重排或合并行。
 */
export function MarkdownWithLineNumbers({ content, startLine = 1, className }: MarkdownWithLineNumbersProps) {
  const { m, rows } = useMemo(() => {
    const instance = getMarked();
    // marked 会把 \r\n 归一化成 \n，先统一换行符，保证 block.raw 拼接后与源文本对齐。
    const normalized = content.replace(/\r\n?/g, "\n");
    const sourceLines = normalized === "" ? [] : normalized.split("\n");
    const blocks = (normalized ? instance.lexer(normalized) : []) as unknown as Tok[];

    // 用 block.raw 的累积长度确定每个 block 覆盖的字符区间，再把每个源行起点映射到所属 block。
    const ranges: { start: number; end: number; block: Tok }[] = [];
    let offset = 0;
    for (const block of blocks) {
      const raw = typeof block.raw === "string" ? block.raw : "";
      ranges.push({ start: offset, end: offset + raw.length, block });
      offset += raw.length;
    }
    const aligned = blocks.map((b) => b.raw).join("") === normalized;

    const lineStarts: number[] = [];
    let pos = 0;
    for (const line of sourceLines) {
      lineStarts.push(pos);
      pos += line.length + 1;
    }

    const nextRows: Row[] = sourceLines.map((text, i) => {
      let block: Tok | null = null;
      if (aligned) {
        const start = lineStarts[i];
        for (const range of ranges) {
          if (start >= range.start && start < range.end) {
            block = range.block;
            break;
          }
        }
        // 行尾空行等边界：找最后一个 start <= 该行起点的 block。
        if (!block) {
          for (let j = ranges.length - 1; j >= 0; j--) {
            if (ranges[j].start <= lineStarts[i]) {
              block = ranges[j].block;
              break;
            }
          }
        }
      }
      return { no: startLine + i, text, block };
    });

    return { m: instance, rows: nextRows };
  }, [content, startLine]);

  return (
    <div className={className} data-testid="md-with-line-numbers">
      {rows.map((row) => {
        const type = row.block?.type ?? "";
        let contentClass = "min-w-0 flex-1 whitespace-pre-wrap break-words leading-[1.7]";
        if (type === "code" || type === "html") contentClass += " font-mono text-[0.95em]";
        return (
          <div key={row.no} className="flex items-start" data-line={row.no}>
            <span
              aria-hidden="true"
              className="w-10 shrink-0 select-none pr-3 text-right font-mono text-[11px] leading-[1.7] text-muted-foreground/60"
            >
              {row.no}
            </span>
            <span className={contentClass}>{renderRowContent(m, row)}</span>
          </div>
        );
      })}
    </div>
  );
}
