import { useLayoutEffect, useRef } from "react";

/** Fit the shared footer to the rendered controls, including user font sizing. */
export function useSessionsFooterLayout(hasPager: boolean, hasBatchBar: boolean) {
  const viewRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const view = viewRef.current;
    const header = view?.querySelector(".sessions-view__header");
    const batchBar = view?.querySelector(".sessions-view__batch");
    const footer = view?.querySelector(".sessions-footer");
    const row = footer?.querySelector(".sessions-footer__row");
    const pager = row?.querySelector(".sessions-footer__pager");
    const archive = row?.querySelector(".sessions-footer__archive");
    if (!view || !header || !footer || !row || !archive) return;

    const fit = () => {
      const gap = parseFloat(getComputedStyle(row).columnGap);
      // Exact centering needs enough space for the archive on both sides of the pager.
      const inline = !!pager && row.getBoundingClientRect().width >=
        pager.getBoundingClientRect().width + 2 * (gap + archive.getBoundingClientRect().width);
      row.toggleAttribute("data-inline", inline);

      const available = view.clientHeight - header.getBoundingClientRect().height -
        (batchBar?.getBoundingClientRect().height ?? 0) - footer.getBoundingClientRect().height;
      // Keep a usable list viewport; otherwise scroll the whole view, including the footer.
      view.toggleAttribute("data-fixed-footer", available >= 4 * parseFloat(getComputedStyle(view).fontSize));
    };

    fit();
    if (typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(fit);
    });
    for (const el of [view, header, batchBar, footer, row, pager, archive]) {
      if (el) observer.observe(el, { box: "border-box" });
    }
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [hasPager, hasBatchBar]);

  return viewRef;
}
