
import { useEffect, useMemo, useRef, useState } from "react";
import { oneDark } from "react-syntax-highlighter/dist/esm/styles/prism";
import { Check, Copy, WrapText } from "lucide-react";
import { registerPrismLanguages } from "./prism-languages";

// 语言白名单与注册集中在 prism-languages.ts（全仓库一份）。用 PrismLight 而非
// Prism 是为了不把 prism 的 ~300 种语言全打进包——详见该模块的注释。
const SyntaxHighlighter = registerPrismLanguages();

interface CodeBlockProps {
  language: string;
  code: string;
}

// Fixed style object — never changes, so SyntaxHighlighter never re-renders due to style
const BASE_STYLE = {
  margin: 0,
  borderRadius: "0.5rem",
  fontSize: "0.75rem",
  lineHeight: "1.6",
  overflowX: "auto" as const,
};

const LINE_NUMBER_STYLE = {
  color: "#555",
  fontSize: "0.7rem",
  minWidth: "2.5em",
  userSelect: "none" as const,
};

export function CodeBlock({ language, code }: CodeBlockProps) {
  const [copied, setCopied] = useState(false);
  const [wrap, setWrap] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const toggleWrap = () => setWrap((w) => !w);

  // 通过 useEffect 同步 DOM 样式：保留"避免 SyntaxHighlighter 重渲染"的性能优势
  // （不把 wrap 作为 props 传给 SyntaxHighlighter），同时保证组件重新挂载或
  // state 变化后 DOM 与 state 一致（原直接操作 DOM 在重新挂载时会出现 state
  // 与 DOM 状态不同步）。
  useEffect(() => {
    const pre = containerRef.current?.querySelector("pre");
    if (!pre) return;
    const inShare = Boolean(containerRef.current?.closest(".share-prose"));
    const shouldWrap = wrap || inShare;
    pre.style.whiteSpace = shouldWrap ? "pre-wrap" : "pre";
    pre.style.overflowWrap = shouldWrap ? "anywhere" : "normal";
    pre.style.wordBreak = shouldWrap ? (inShare ? "break-word" : "break-all") : "normal";
    pre.style.overflowX = shouldWrap ? "hidden" : "auto";
    const codeEl = pre.querySelector("code");
    if (codeEl) {
      codeEl.style.whiteSpace = shouldWrap ? "pre-wrap" : "pre";
    }
    // 横向滚动条自动隐藏：真正的滚动容器是这个 <pre>（SyntaxHighlighter 渲染出来的），
    // 挂上标记后由对话容器的 delegate 统一驱动显隐（见 scrollbar-autohide.ts）。
    // 自动换行时 overflowX=hidden，本来就没有滚动条，标记留着也无害。
    pre.setAttribute("data-scrollbar-autohide", "");
  }, [wrap]);

  // Memoised so the object reference stays stable across parent re-renders
  const customStyle = useMemo(() => BASE_STYLE, []);

  return (
    <div ref={containerRef} className="relative group my-3">
      <div className="absolute right-2 top-2 z-10 flex gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
        <button
          onClick={toggleWrap}
          aria-label={wrap ? "关闭自动换行" : "开启自动换行"}
          title={wrap ? "关闭自动换行" : "开启自动换行"}
          className={`p-1.5 rounded bg-zinc-700/80 hover:text-white transition-colors ${
            wrap ? "text-white" : "text-zinc-300"
          }`}
        >
          <WrapText className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={handleCopy}
          aria-label="复制代码"
          title="复制代码"
          className="p-1.5 rounded bg-zinc-700/80 text-zinc-300 hover:text-white transition-colors"
        >
          {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
        </button>
      </div>
      <SyntaxHighlighter
        language={language || "text"}
        style={oneDark}
        showLineNumbers
        lineNumberStyle={LINE_NUMBER_STYLE}
        customStyle={customStyle}
      >
        {code}
      </SyntaxHighlighter>
    </div>
  );
}
