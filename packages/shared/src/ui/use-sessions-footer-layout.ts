import { useLayoutEffect, useRef } from "react";

/** Fit the shared footer to the rendered controls, including user font sizing. */
export function useSessionsFooterLayout(hasPager: boolean) {
  const viewRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const view = viewRef.current;
    const body = view?.querySelector(".sessions-view__body");
    const top = body?.querySelector(".sessions-view__top");
    const row = view?.querySelector(".sessions-footer__row");
    const pager = row?.querySelector(".sessions-footer__pager");
    const archive = row?.querySelector(".sessions-footer__archive");
    if (!body || !top || !row || !archive) return;

    const fit = () => {
      const gap = parseFloat(getComputedStyle(row).columnGap);
      // Exact centering needs enough space for the archive on both sides of the pager.
      const inline = !!pager && row.getBoundingClientRect().width >=
        pager.getBoundingClientRect().width + 2 * (gap + archive.getBoundingClientRect().width);
      row.toggleAttribute("data-inline", inline);

      // Sticky positioning doesn't change the scrollport size or the header's flow height.
      const available = body.clientHeight - top.getBoundingClientRect().height;
      top.toggleAttribute("data-sticky", available >= 4 * parseFloat(getComputedStyle(body).fontSize));
    };

    fit();
    if (typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(fit);
    });
    for (const el of [body, top, row, pager, archive]) {
      if (el) observer.observe(el, { box: "border-box" });
    }
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [hasPager]);

  return viewRef;
}
