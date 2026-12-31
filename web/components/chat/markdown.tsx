"use client";

import ReactMarkdown from "react-markdown";
import { markdownRemarkPlugins } from "@ethan/shared/lib/markdown";
import type { Components } from "react-markdown";
import "katex/dist/katex.min.css";
import { CodeBlock } from "@ethan/shared/components/code-block";
import { PlainCodeBlock } from "@ethan/shared/components/plain-code-block";
import { MermaidBlock } from "@ethan/shared/components/mermaid-block";
import { CalloutBlock } from "@ethan/shared/components/callout";
import { Children, forwardRef, isValidElement, useMemo, useState, useEffect } from "react";
import { Lightbox, type LightboxImage } from "./lightbox";
import { splitSpeakSentences } from "@ethan/shared/lib/speak";

let _katex: typeof import("katex").default | undefined;
let _katexLoading: Promise<void> | undefined;
function loadKatex() {
  if (!_katexLoading) {
    _katexLoading = import("katex").then(m => { _katex = m.default; });
  }
  return _katexLoading;
}

// CommonMark 规定 ** 紧内侧不能有空格，否则不渲染加粗。
// 此函数去掉 AI 生成文本中 ** 内侧的多余空白，修复渲染。
// 气泡与阅读模式都必须经过此函数，保证「渲染后的纯文本」字符序列一致，
// 这样按字符偏移存储的标注在两边都能精确回显。
export function fixBold(text: string): string {
  return text.replace(/\*\*[ \t]*((?:[^*\n]|\*(?!\*))+?)[ \t]*\*\*/g, (_, inner) => {
    const trimmed = inner.trim();
    return trimmed ? `**${trimmed}**` : `**${inner}**`;
  });
}

// ---- 数学公式渲染 ----
// LLM 常输出 $$...$$ / $...$ 包裹的 LaTeX（如 $$\text{¥94.59}+...$$），此前只会原样
// 漏出。这里用轻量 remark 插件把 text 节点里的公式拆成 span 元素，交给 KaTeX 真渲染
// （代码块/行内 code 是独立 mdast 节点，天然不受影响）。
// 标注偏移基于渲染后纯文本（highlight.ts 的 TreeWalker），KaTeX html 输出的 text 节点
// 仍可被遍历，且气泡与阅读模式共用本组件，两端 DOM 保持一致。

// $$...$$ 总是公式；单 $...$ 常见于货币（"价格 $5 和 $9"），仅当内容含 LaTeX 命令
// 特征（反斜杠/上下标）时才按公式处理，避免货币被误渲染。
const MATH_RE = /\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g;

/* eslint-disable @typescript-eslint/no-explicit-any */
function remarkMath(): (tree: any) => void {
  // 把一个 text 节点拆成 [text, inlineMath, text, ...]；无公式时返回 null
  const split = (value: string): any[] | null => {
    if (!value.includes("$")) return null;
    const out: any[] = [];
    let last = 0;
    let m: RegExpExecArray | null;
    MATH_RE.lastIndex = 0;
    while ((m = MATH_RE.exec(value)) !== null) {
      const isDisplayDollar = m[1] !== undefined;
      const latex = (isDisplayDollar ? m[1] : m[2]).trim();
      // 非公式（如货币 $50）不能吞掉右侧 $：回退 lastIndex，让该 $ 可作为
      // 后续公式（如 $x^2$）的起始定界符，否则紧随其后的公式会漏渲染
      if (!latex || (!isDisplayDollar && !/[\\^_]/.test(latex))) {
        MATH_RE.lastIndex = m.index + (isDisplayDollar ? 2 : 1);
        continue;
      }
      // $$...$$ 夹在其他文字中间（如行内合计式）按行内渲染；独占段落才用 display 模式
      const alone =
        value.slice(0, m.index).trim() === "" && value.slice(m.index + m[0].length).trim() === "";
      const display = isDisplayDollar && alone;
      if (m.index > last) out.push({ type: "text", value: value.slice(last, m.index) });
      out.push({
        type: "inlineMath",
        data: {
          hName: "span",
          hProperties: { className: [display ? "math-block" : "math-inline"], "data-latex": latex },
        },
      });
      last = m.index + m[0].length;
    }
    if (last === 0) return null;
    out.push({ type: "text", value: value.slice(last) });
    return out;
  };

  return (tree) => {
    const walk = (node: any) => {
      if (!node || !Array.isArray(node.children)) return;
      const next: any[] = [];
      for (const child of node.children) {
        if (child?.type === "text" && typeof child.value === "string") {
          const parts = split(child.value);
          if (parts) {
            next.push(...parts);
            continue;
          }
        }
        walk(child);
        next.push(child);
      }
      node.children = next;
    };
    walk(tree);
  };
}

function MathSpan({ latex, display }: { latex: string; display: boolean }) {
  const [ready, setReady] = useState(!!_katex);
  useEffect(() => {
    if (!_katex) loadKatex().then(() => setReady(true));
  }, []);
  const html = useMemo(() => {
    if (!_katex) return null;
    try {
      return _katex.renderToString(latex, { displayMode: display, throwOnError: false, output: "html" });
    } catch {
      return null;
    }
  }, [latex, display, ready]);
  if (!html) return <code className="bg-background/50 px-1 py-0.5 rounded text-xs font-mono">{latex}</code>;
  // display 时 KaTeX 自带 katex-display 样式（居中块级），外层 span 仅作挂载点
  return <span dangerouslySetInnerHTML={{ __html: html }} />;
}


export const markdownComponents: Components = {
  // 外链一律新开标签页，避免点击后把当前会话页面顶走（回不来）。
  // 锚点链接（#xxx）保持默认行为，仍在页内跳转。
  a: ({ href, children }) => {
    const url = String(href || "");
    if (!url || url.startsWith("#")) {
      return <a href={href}>{children}</a>;
    }
    return (
      <a href={href} target="_blank" rel="noopener noreferrer" className="break-all">
        {children}
      </a>
    );
  },
  code: ({ className, children }) => {
    const match = /language-(\w+)/.exec(className || "");
    const raw = String(children);
    const lang = match?.[1] || "";
    if (lang === "mermaid") {
      return <MermaidBlock code={raw.replace(/\n$/, "")} />;
    }
    if (match) {
      return <CodeBlock language={lang} code={raw.replace(/\n$/, "")} />;
    }
    if (raw.includes("\n")) {
      return <PlainCodeBlock code={raw.replace(/\n$/, "")} />;
    }
    return <code className="bg-background/50 px-1 py-0.5 rounded text-xs font-mono break-all">{children}</code>;
  },
  pre: ({ children }) => <>{children}</>,
  span: ({ className, children, ...rest }) => {
    const cls = String(className || "");
    if (cls.includes("math-inline") || cls.includes("math-block")) {
      const latex = String((rest as Record<string, unknown>)["data-latex"] || "");
      return <MathSpan latex={latex} display={cls.includes("math-block")} />;
    }
    return <span className={className}>{children}</span>;
  },
  // data-scrollbar-autohide：对话容器的事件委托据此接管横向滚动条的显隐
  // （见 shared/lib/scrollbar-autohide.ts 的 delegate 选项）。
  table: ({ children }) => (
    <div className="table-wrapper" data-scrollbar-autohide>
      <table>{children}</table>
    </div>
  ),
  // `> [!NOTE]` 等渲染成 callout；普通引用保持 blockquote 默认样式
  blockquote: ({ node, children }) => <CalloutBlock node={node}>{children}</CalloutBlock>,
};

// ---- 朗读跟读高亮 ----

/** 在 DOM 文本节点里找到每段句子的字符区间（偏移相对整棵子树的纯文本）。 */
function locateSentenceRanges(
  root: HTMLElement,
  segments: string[],
): { start: number; end: number }[] {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes: { node: Text; start: number; end: number }[] = [];
  let offset = 0;
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const value = (n as Text).data;
    if (!value) continue;
    nodes.push({ node: n as Text, start: offset, end: offset + value.length });
    offset += value.length;
  }
  const ranges: { start: number; end: number }[] = [];
  let cursor = 0;
  for (const seg of segments) {
    const start = offset >= 0 ? root.textContent!.indexOf(seg, cursor) : -1;
    if (start < 0) continue;
    ranges.push({ start, end: start + seg.length });
    cursor = start + seg.length;
  }
  return ranges;
}

/** 把 [start, end) 区间包进 <mark data-speaking>，可跨多个文本节点。 */
function wrapRange(start: number, end: number, root: HTMLElement): void {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const targets: { node: Text; from: number; to: number }[] = [];
  let offset = 0;
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const textNode = n as Text;
    const len = textNode.data.length;
    const nodeStart = offset;
    const nodeEnd = offset + len;
    offset = nodeEnd;
    if (nodeEnd <= start || nodeStart >= end) continue;
    targets.push({
      node: textNode,
      from: Math.max(0, start - nodeStart),
      to: Math.min(len, end - nodeStart),
    });
  }
  for (const { node, from, to } of targets) {
    const range = document.createRange();
    range.setStart(node, from);
    range.setEnd(node, to);
    const mark = document.createElement("mark");
    mark.dataset.speaking = "1";
    mark.className = "reading-speak-mark";
    try {
      range.surroundContents(mark);
    } catch {
      /* 跨元素边界时 surroundContents 会抛，跳过这一段 */
    }
  }
}

// 气泡与阅读模式共用同一个渲染入口，确保 DOM 文本节点序列完全一致，
// 标注偏移（基于渲染后纯文本）在两边才能对齐。
export const MarkdownContent = forwardRef<
  HTMLDivElement,
  {
    content: string;
    className?: string;
    variant?: "bubble" | "share";
    streaming?: boolean;
    breaks?: boolean;
    /** 朗读跟读：高亮第几段（按句末标点切分），-1 = 不高亮 */
    speakSentence?: number;
  }
>(({ content, className, variant = "bubble", streaming = false, breaks = false, speakSentence = -1 }, ref) => {
  const [lightboxIndex, setLightboxIndex] = useState(0);
  const [lightboxOpen, setLightboxOpen] = useState(false);
  // 流式期间用于「延后解析」的 content 快照：见下方 parsed 的说明
  const [deferredContent, setDeferredContent] = useState(content);

  const allImages = useMemo<LightboxImage[]>(() => {
    const imgs: LightboxImage[] = [];
    const imgRe = /!\[([^\]]*)\]\(([^)]+)\)/g;
    let m: RegExpExecArray | null;
    while ((m = imgRe.exec(content)) !== null) {
      imgs.push({ url: m[2], title: m[1] || "" });
    }
    return imgs;
  }, [content]);

  const components = useMemo<Components>(() => ({
    ...markdownComponents,
    p: ({ node, children }) => {
      const hastChildren = (node?.children ?? []) as Array<{ type?: string; tagName?: string; value?: string }>;
      const imgCount = hastChildren.filter((c) => c.type === "element" && c.tagName === "img").length;
      const onlyImages =
        imgCount >= 2 &&
        hastChildren.every(
          (c) =>
            (c.type === "element" && (c.tagName === "img" || c.tagName === "br")) ||
            (c.type === "text" && !c.value?.trim()),
        );
      if (onlyImages) {
        const items = Children.toArray(children).filter((child) => isValidElement(child) && child.type !== "br");
        return (
          <div
            className={`not-prose my-2 grid gap-2 grid-cols-4 [&>img]:my-0 [&>img]:aspect-square [&>img]:h-full [&>img]:w-full [&>img]:rounded-lg [&>img]:object-cover`}
          >
            {items}
          </div>
        );
      }
      return <p>{children}</p>;
    },
    img: ({ src, alt, title }) => {
      const url = String(src || "");
      return (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={url}
          alt={alt || ""}
          title={title || undefined}
          className="cursor-zoom-in max-h-96 rounded-lg"
          onClick={() => {
            const idx = allImages.findIndex(img => img.url === url);
            setLightboxIndex(idx >= 0 ? idx : 0);
            setLightboxOpen(true);
          }}
        />
      );
    },
  }), [allImages]);

  // 流式期间把解析节流到 ~8fps：react-markdown 是同步全文重解析，开销随正文长度增长，
  // 之前每个刷新帧都重解析一次，长回复时几乎吃满主线程。定稿（streaming=false）时
  // 立即跟上最新 content，保证最终渲染完全一致。
  useEffect(() => {
    if (!streaming) {
      setDeferredContent(content);
      return;
    }
    const t = setTimeout(() => setDeferredContent(content), 120);
    return () => clearTimeout(t);
  }, [content, streaming]);

  // 缓存 markdown 解析结果：解析用的 content 不变时不重新解析（react-markdown 解析是同步阻塞主线程的昂贵操作）
  const parsed = useMemo(
    () => (
      <ReactMarkdown remarkPlugins={markdownRemarkPlugins([remarkMath as never], { breaks })} components={components}>
        {fixBold(deferredContent)}
      </ReactMarkdown>
    ),
    [deferredContent, components, breaks],
  );

  // 朗读跟读高亮：解析完 DOM 后给第 N 段文本包一层 <mark>。
  // 不动 Markdown 渲染链路（只改渲染结果），所以标注偏移所依赖的文本序列不受影响——
  // <mark> 只是包住已有文本节点，纯文本内容与顺序不变。
  useEffect(() => {
    const root = typeof ref === "object" && ref ? ref.current : null;
    if (!root) return;
    let marks = root.querySelectorAll<HTMLElement>("mark[data-speaking]");
    const clear = () => {
      for (const mark of Array.from(marks)) {
        const parent = mark.parentNode;
        if (!parent) continue;
        while (mark.firstChild) parent.insertBefore(mark.firstChild, mark);
        parent.removeChild(mark);
        parent.normalize();
      }
      marks = root.querySelectorAll<HTMLElement>("mark[data-speaking]");
    };
    if (speakSentence < 0) {
      clear();
      return;
    }
    clear();
    // 切句规则来自 shared，和朗读侧是同一份实现——不一致会让高亮错位
    const segments = splitSpeakSentences((root.textContent || "").trim());
    const ranges = locateSentenceRanges(root, segments);
    const target = ranges[speakSentence];
    if (!target) return;
    wrapRange(target.start, target.end, root);
    return clear;
  }, [speakSentence, deferredContent, ref]);

  return (
    <div
      ref={ref}
      className={
        variant === "share"
          ? `share-prose ${className ?? ""}`
          : `prose prose-sm dark:prose-invert max-w-none bubble-prose ${className ?? ""}`
      }
    >
      {parsed}
      <Lightbox
        images={allImages}
        index={lightboxIndex}
        open={lightboxOpen}
        onOpenChange={setLightboxOpen}
        onIndexChange={setLightboxIndex}
      />
    </div>
  );
});
MarkdownContent.displayName = "MarkdownContent";
