import type { ReactNode } from "react";
import { cloneElement, isValidElement } from "react";
import { AlertTriangle, CheckCircle2, Info, Lightbulb, OctagonAlert } from "lucide-react";

/**
 * GitHub 风格 alert 语法：blockquote 第一行写 `[!NOTE]` / `[!TIP]` / `[!IMPORTANT]` /
 * `[!WARNING]` / `[!CAUTION]`。渲染成带图标 + 标题的 callout 块；普通 `>` 引用仍走默认样式。
 * 识别放在 shared，web / desktop 两端的 markdown 渲染器共用同一份逻辑。
 */

export type CalloutKind = "note" | "tip" | "important" | "warning" | "caution";

const KIND_ALIASES: Record<string, CalloutKind> = {
  note: "note", 备注: "note", 说明: "note", 信息: "note", info: "note",
  tip: "tip", 建议: "tip", 技巧: "tip", 提示: "tip",
  important: "important", 重要: "important",
  warning: "warning", 注意: "warning", 警告: "warning",
  caution: "caution", 危险: "caution", 警示: "caution",
};

const KIND_META: Record<CalloutKind, { label: string; icon: typeof Info; cls: string }> = {
  note:      { label: "备注", icon: Info,          cls: "callout-note" },
  tip:       { label: "建议", icon: Lightbulb,     cls: "callout-tip" },
  important: { label: "重要", icon: CheckCircle2,  cls: "callout-important" },
  warning:   { label: "注意", icon: AlertTriangle, cls: "callout-warning" },
  caution:   { label: "警示", icon: OctagonAlert,  cls: "callout-caution" },
};

/** 开头的 `[!TYPE]`，可带 `**` 包裹（模型常写成 `> **[!NOTE]**`） */
const ALERT_HEAD_RE = /^\s*(?:\*\*)?\[\s*!\s*([^\]\s]+?)\s*\](?:\*\*)?/;
/** 整个字符串就是裸标记 */
const BARE_ONLY_RE = /^\s*\[\s*!\s*[^\]\s]+?\s*\]\s*$/;

function firstParagraph(node: any): any | null {
  return (node?.children ?? []).find((c: any) => c.type === "element" && c.tagName === "p") ?? null;
}

/** 从 blockquote 的 hast 节点读第一段纯文本做识别。 */
export function detectCallout(node: any): CalloutKind | null {
  const para = firstParagraph(node);
  if (!para) return null;
  const walk = (n: any): string =>
    n?.type === "text" ? String(n.value ?? "") : (n?.children ?? []).map(walk).join("");
  const m = ALERT_HEAD_RE.exec(walk(para).trimStart());
  if (!m) return null;
  return KIND_ALIASES[m[1].toLowerCase()] ?? null;
}

/** 这个节点是否只是「标记」本身：<strong>[!X]</strong> 或纯文本 "[!X]" */
function isMarkerNode(n: ReactNode): boolean {
  if (isValidElement(n)) {
    if (n.type === "br") return false;
    const kids = (n.props as { children?: ReactNode }).children;
    return typeof kids === "string" && BARE_ONLY_RE.test(kids);
  }
  return typeof n === "string" && BARE_ONLY_RE.test(n);
}

function isBlank(n: ReactNode): boolean {
  if (isValidElement(n)) return false;
  return n === null || n === undefined || n === false || (typeof n === "string" && n.trim() === "");
}

/**
 * 去掉第一段开头的标记。react-markdown 给出的 children 是类似
 * `["[!NOTE]\n正文"]` 或 `[<strong>[!NOTE]</strong>, "\n正文"]` 的列表。
 * 策略：展开第一层 → 跳过前导空白 → 删掉标记节点 → 再删掉紧随的一个 <br> / 前导换行。
 */
function stripMarker(children: ReactNode): ReactNode[] {
  const flat: ReactNode[] = [];
  const push = (n: ReactNode) => (Array.isArray(n) ? n.forEach(push) : flat.push(n));
  push(children);

  let i = 0;
  while (i < flat.length && isBlank(flat[i])) i++;

  // 情况 A：标记和正文在同一个 text 节点里（"[!NOTE]\n正文"）
  const first = flat[i];
  if (typeof first === "string") {
    const rest = first.replace(ALERT_HEAD_RE, "").replace(/^\s*\n/, "");
    return rest.trim() === "" ? flat.slice(i + 1) : [rest, ...flat.slice(i + 1)];
  }
  // 情况 B：<strong>[!NOTE]</strong> 单独一个节点
  if (!isMarkerNode(first)) return flat;
  const after = flat.slice(i + 1);
  // 删掉紧随的 <br>
  if (after.length && isValidElement(after[0]) && after[0].type === "br") return after.slice(1);
  // 删掉紧随文本的前导换行
  if (after.length && typeof after[0] === "string") {
    const t = after[0].replace(/^\s*\n/, "");
    return t === "" ? after.slice(1) : [t, ...after.slice(1)];
  }
  return after;
}

/**
 * blockquote 组件入口。children 是 react-markdown 渲染好的 <p>…</p> 数组；
 * node 是 hast 节点，用来读第一段原文做识别。
 */
export function CalloutBlock({ node, children }: { node: any; children: ReactNode }) {
  const kind = detectCallout(node);
  if (!kind) return <blockquote>{children}</blockquote>;
  const meta = KIND_META[kind];
  const Icon = meta.icon;
  // children 开头可能有 react-markdown 塞的 "\n" 文本节点，先跳过
  const kids = (Array.isArray(children) ? children : [children]) as ReactNode[];
  const start = kids.findIndex((k) => !isBlank(k));
  const head = kids.slice(0, Math.max(start, 0));
  const rest = start < 0 ? [] : kids.slice(start);
  const first = rest[0];
  let body = kids;
  if (isValidElement(first)) {
    const inner = stripMarker((first.props as { children?: ReactNode }).children);
    body = inner.length ? [...head, cloneElement(first, undefined, ...inner), ...rest.slice(1)] : [...head, ...rest.slice(1)];
  }
  return (
    <div className={`callout ${meta.cls}`} data-callout={kind}>
      <div className="callout-head">
        <Icon className="callout-icon" aria-hidden />
        <span className="callout-title">{meta.label}</span>
      </div>
      <div className="callout-body">{body}</div>
    </div>
  );
}
