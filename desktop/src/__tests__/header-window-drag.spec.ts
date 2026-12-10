import { afterEach, expect, it, vi } from "vitest";
import type { MouseEvent } from "react";
import { handleHeaderWindowMouseDown } from "../lib/header-window-drag";
const mocks = vi.hoisted(() => ({ drag: vi.fn(async () => {}), maximize: vi.fn(async () => {}), native: vi.fn(() => true) }));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: mocks.native }));
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => ({ startDragging: mocks.drag, toggleMaximize: mocks.maximize }) }));
afterEach(() => { vi.clearAllMocks(); mocks.native.mockReturnValue(true); });
function event(target: Element, button = 0, detail = 1) { return { target, button, detail } as unknown as MouseEvent<HTMLElement>; }
it("drags plain header content and maximizes on double click", () => {
  const title = document.createElement("h1");
  handleHeaderWindowMouseDown(event(title));
  expect(mocks.drag).toHaveBeenCalledOnce();
  handleHeaderWindowMouseDown(event(title, 0, 2));
  expect(mocks.maximize).toHaveBeenCalledOnce();
});
it("keeps controls and their children clickable", () => {
  for (const tag of ["button", "input", "label", "a", "select", "textarea"]) {
    const control = document.createElement(tag);
    const child = document.createElement("span"); control.append(child);
    handleHeaderWindowMouseDown(event(child));
  }
  expect(mocks.drag).not.toHaveBeenCalled();
});
it("does not call native APIs for right click or Web preview", () => {
  const title = document.createElement("h1");
  handleHeaderWindowMouseDown(event(title, 2));
  mocks.native.mockReturnValue(false);
  handleHeaderWindowMouseDown(event(title));
  expect(mocks.drag).not.toHaveBeenCalled();
});
