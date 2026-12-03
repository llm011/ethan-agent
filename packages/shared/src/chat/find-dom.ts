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
    const nodes: { node: Text; start: number; end: number }[] = [];
    let text = "";
    const walker = document.createTreeWalker(message, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode as Text;
      let parent = node.parentElement;
      let hidden = false;
      while (parent && parent !== message) {
        const style = getComputedStyle(parent);
        if (parent.matches('script, style, button, textarea, [data-find-ignore], [aria-hidden="true"]') ||
            parent.hidden || style.display === "none" || style.visibility === "hidden" ||
            (parent.tagName === "DETAILS" && !(parent as HTMLDetailsElement).open && !parent.querySelector('summary')?.contains(node))) {
          hidden = true; break;
        }
        parent = parent.parentElement;
      }
      if (hidden || !node.data) continue;
      const start = text.length;
      text += node.data;
      nodes.push({ node, start, end: text.length });
    }
    for (const span of literalMatches(text, query)) {
      const first = nodes.find(n => n.end > span.start);
      const last = nodes.find(n => n.end >= span.end);
      if (!first || !last) continue;
      const range = document.createRange();
      range.setStart(first.node, span.start - first.start);
      range.setEnd(last.node, span.end - last.start);
      matches.push({ messageIndex: Number(message.dataset.msgIdx), ...span, range });
    }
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
