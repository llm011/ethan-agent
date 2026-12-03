export interface RenderedFindMatch {
  messageIndex: number;
  start: number;
  end: number;
  range: Range;
}

export function literalMatches(text: string, query: string): { start: number; end: number }[] {
  if (!query) return [];
  const re = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
  return Array.from(text.matchAll(re), m => ({ start: m.index!, end: m.index! + m[0].length }));
}

/** Read rendered text without wrapping/splitting React or reading-annotation nodes. */
export function findRenderedText(root: HTMLElement, query: string): RenderedFindMatch[] {
  if (!query) return [];
  const matches: RenderedFindMatch[] = [];
  root.querySelectorAll<HTMLElement>('[data-msg-idx]').forEach(message => {
    let nodes: { node: Text; start: number; end: number }[] = [];
    let text = "";
    let offset = 0;
    // Separate searchable runs at block/line boundaries and excluded subtrees.
    // Never create a Range that jumps over hidden/button text; inline formatting
    // (strong, links, annotation marks, syntax tokens) remains one contiguous run.
    const flush = () => {
      for (const span of literalMatches(text, query)) {
        const first = nodes.find(n => n.end > span.start);
        const last = nodes.find(n => n.end >= span.end);
        if (!first || !last) continue;
        const range = document.createRange();
        range.setStart(first.node, span.start - first.start);
        range.setEnd(last.node, span.end - last.start);
        matches.push({ messageIndex: Number(message.dataset.msgIdx),
          start: offset + span.start, end: offset + span.end, range });
      }
      offset += text.length + 1;
      text = "";
      nodes = [];
    };
    const visit = (node: Node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        const leaf = node as Text;
        if (!leaf.data) return;
        const start = text.length;
        text += leaf.data;
        nodes.push({ node: leaf, start, end: text.length });
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      const el = node as HTMLElement;
      const style = getComputedStyle(el);
      if (el.matches('script, style, button, textarea, [data-find-ignore], [aria-hidden="true"]') ||
          el.hidden || style.display === "none" || style.visibility === "hidden") {
        flush();
        return;
      }
      const block = el.matches('p, div, section, article, header, footer, blockquote, pre, ul, ol, li, table, tr, td, th, h1, h2, h3, h4, h5, h6, hr, br, details, summary') ||
        /^(block|flex|grid|table|list-item|flow-root)/.test(style.display);
      if (block) flush();
      if (el.tagName === "DETAILS" && !(el as HTMLDetailsElement).open) {
        const summary = Array.from(el.children).find(child => child.tagName === "SUMMARY");
        if (summary) visit(summary);
        flush();
      } else {
        Array.from(el.childNodes).forEach(visit);
      }
      if (block) flush();
    };
    Array.from(message.childNodes).forEach(visit);
    flush();
  });
  return matches;
}

/** CSS Highlight paints ranges without changing DOM: saved annotation spans remain intact. */
export function paintFindRanges(name: string, matches: RenderedFindMatch[], index: number): () => void {
  const api = (globalThis as unknown as { CSS?: { highlights?: Map<string, unknown> }; Highlight?: new (...ranges: Range[]) => unknown });
  if (!api.CSS?.highlights || !api.Highlight) return () => {};
  api.CSS.highlights.set(name, new api.Highlight(...matches.map(m => m.range)));
  api.CSS.highlights.set(`${name}-active`, new api.Highlight(...(matches[index] ? [matches[index].range] : [])));
  return () => { api.CSS?.highlights?.delete(name); api.CSS?.highlights?.delete(`${name}-active`); };
}
