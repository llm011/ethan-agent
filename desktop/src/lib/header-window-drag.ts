import type { MouseEvent } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";

/** Only non-interactive header space controls the native window. */
export function handleHeaderWindowMouseDown(event: MouseEvent<HTMLElement>) {
  if (event.button !== 0 || !isTauri()) return;
  const target = event.target;
  if (!(target instanceof Element) || target.closest(
    'button, a, input, select, textarea, label, [role="button"], [data-slot="button"], [contenteditable="true"], [tabindex]',
  )) return;
  const window = getCurrentWindow();
  const action = event.detail === 2 ? window.toggleMaximize() : window.startDragging();
  void action.catch((error) => console.warn("Window header action failed", error));
}
