import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import {
  createScrollbarVisibility,
  isPointerOnScrollbar,
  SCROLLBAR_AUTOHIDE_ATTR,
  SCROLLBAR_GUTTER_FALLBACK_PX,
  SCROLLBAR_HIDE_DELAY_MS,
  SCROLLBAR_VISIBLE_ATTR,
  useScrollbarAutoHide,
} from "@ethan/shared/lib/scrollbar-autohide";

// 左右侧面板滚动条自动隐藏的契约：
//   1) 未滚动 → 滑块隐藏；滚动 → 立即显示；停止后延迟 HIDE_DELAY 再隐藏；
//   2) 指针停在滚动条槽位上 → 显示（滚动条伪元素不吃 :hover，只能靠 JS 判断）；
//   3) 内容不可滚动时，指针在右缘也不显示（那里是普通内容区）；
//   4) 只改 data-scrollbar-visible，不碰 scrollTop / overflow / 宽度 → 无布局位移；
//   5) 两个真实滚动容器（侧栏列表、预览正文）都带 data-scrollbar-autohide。
//
// jsdom 不做布局，滚不动真实容器：这里用「直接派发 scroll 事件 + 假定时器」
// 驱动状态机，几何量（scrollHeight / clientHeight / 槽位宽度）按需手工定义。

function Harness() {
  const ref = useScrollbarAutoHide<HTMLDivElement>();
  return (
    <div
      ref={ref}
      data-scrollbar-autohide
      data-testid="scroller"
      style={{ overflowY: "auto" }}
    >
      <div>content</div>
    </div>
  );
}

/** 把容器设成「纵向可滚动」：内容比视口高。 */
function makeScrollable(el: HTMLElement) {
  Object.defineProperty(el, "scrollHeight", { value: 2000, configurable: true });
  Object.defineProperty(el, "clientHeight", { value: 400, configurable: true });
}

function visible(el: HTMLElement): boolean {
  return el.getAttribute(SCROLLBAR_VISIBLE_ATTR) === "true";
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("createScrollbarVisibility：显隐状态机", () => {
  it("初始隐藏；滚动后立即显示", () => {
    let now = 0;
    const s = createScrollbarVisibility(() => now);
    expect(s.visible).toBe(false);
    s.scroll();
    expect(s.visible).toBe(true);
  });

  it("停止滚动后满 HIDE_DELAY 才隐藏，差 1ms 仍显示", () => {
    let now = 0;
    const s = createScrollbarVisibility(() => now);
    s.scroll();
    now = SCROLLBAR_HIDE_DELAY_MS - 1;
    expect(s.tick()).toBe(true);
    now = SCROLLBAR_HIDE_DELAY_MS;
    expect(s.tick()).toBe(false);
  });

  it("持续滚动会不断顺延隐藏时刻", () => {
    let now = 0;
    const s = createScrollbarVisibility(() => now);
    s.scroll();
    // 每隔不到 HIDE_DELAY 就再滚一下，滑块应一直显示
    for (let i = 0; i < 5; i++) {
      now += SCROLLBAR_HIDE_DELAY_MS - 100;
      s.scroll();
      expect(s.tick()).toBe(true);
    }
    // 停手后满 HIDE_DELAY 才隐藏
    now += SCROLLBAR_HIDE_DELAY_MS;
    expect(s.tick()).toBe(false);
  });

  it("指针停在滚动条上时显示，与滚动状态相互独立", () => {
    let now = 0;
    const s = createScrollbarVisibility(() => now);
    s.setHovering(true);
    expect(s.visible).toBe(true);
    // 悬停期间即使没有任何滚动，tick 也不会把它收掉
    expect(s.tick()).toBe(true);
    s.setHovering(false);
    expect(s.visible).toBe(false);
  });

  it("滚动延时未到时指针离开，滑块靠滚动延时继续显示", () => {
    let now = 0;
    const s = createScrollbarVisibility(() => now);
    s.setHovering(true);
    s.scroll();
    s.setHovering(false);
    now = SCROLLBAR_HIDE_DELAY_MS - 1;
    expect(s.tick()).toBe(true);
    now = SCROLLBAR_HIDE_DELAY_MS;
    expect(s.tick()).toBe(false);
  });
});

describe("isPointerOnScrollbar：指针是否落在滚动条槽位", () => {
  function scroller(offsetWidth: number, clientWidth: number, right = 260) {
    const el = document.createElement("div");
    Object.defineProperty(el, "offsetWidth", { value: offsetWidth, configurable: true });
    Object.defineProperty(el, "clientWidth", { value: clientWidth, configurable: true });
    el.getBoundingClientRect = () => ({ right, left: 0, top: 0, bottom: 400, width: right, height: 400, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    return el;
  }

  it("槽位占布局宽度时（始终显示滚动条的系统），按实测宽度判断", () => {
    const el = scroller(260, 254); // 6px 槽位
    expect(isPointerOnScrollbar(el, 259)).toBe(true);
    expect(isPointerOnScrollbar(el, 255)).toBe(true);
    expect(isPointerOnScrollbar(el, 253)).toBe(false);
    expect(isPointerOnScrollbar(el, 100)).toBe(false);
  });

  it("槽位是浮层式、量不出宽度时，回退到 CSS 声明的宽度", () => {
    const el = scroller(260, 260); // offsetWidth === clientWidth
    expect(isPointerOnScrollbar(el, 260 - SCROLLBAR_GUTTER_FALLBACK_PX)).toBe(true);
    expect(isPointerOnScrollbar(el, 260 - SCROLLBAR_GUTTER_FALLBACK_PX - 1)).toBe(false);
  });
});

describe("useScrollbarAutoHide：DOM 行为", () => {
  it("挂载时标记为隐藏，并带自动隐藏标记", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    expect(el.hasAttribute(SCROLLBAR_AUTOHIDE_ATTR)).toBe(true);
    expect(el.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
  });

  it("滚动 → 立即显示；停止后满 HIDE_DELAY 隐藏", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    fireEvent.scroll(el);
    expect(visible(el)).toBe(true);
    act(() => { vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS - 1); });
    expect(visible(el)).toBe(true);
    act(() => { vi.advanceTimersByTime(1); });
    expect(visible(el)).toBe(false);
  });

  it("连续滚动只以最后一次为准计延时", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    fireEvent.scroll(el);
    act(() => { vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS - 50); });
    fireEvent.scroll(el); // 顺延
    act(() => { vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS - 50); });
    // 距第一次滚动已超过 HIDE_DELAY，但距最后一次还没有 → 仍显示
    expect(visible(el)).toBe(true);
    act(() => { vi.advanceTimersByTime(50); });
    expect(visible(el)).toBe(false);
  });

  it("指针停在滚动条槽位上时显示，移到内容上 / 离开后隐藏", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    makeScrollable(el);
    el.getBoundingClientRect = () => ({ right: 260, left: 0, top: 0, bottom: 400, width: 260, height: 400, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    fireEvent.pointerMove(el, { clientX: 258 });
    expect(visible(el)).toBe(true);
    fireEvent.pointerMove(el, { clientX: 120 });
    expect(visible(el)).toBe(false);
    fireEvent.pointerMove(el, { clientX: 258 });
    expect(visible(el)).toBe(true);
    fireEvent.pointerLeave(el);
    expect(visible(el)).toBe(false);
  });

  it("内容不可滚动时，指针在右缘也不显示", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    // jsdom 默认 scrollHeight === clientHeight === 0 → 不可滚动
    el.getBoundingClientRect = () => ({ right: 260, left: 0, top: 0, bottom: 400, width: 260, height: 400, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    fireEvent.pointerMove(el, { clientX: 259 });
    expect(visible(el)).toBe(false);
  });

  it("只改显隐属性：不写 scrollTop、不改 overflow 与尺寸（无布局位移）", () => {
    const { getByTestId } = render(<Harness />);
    const el = getByTestId("scroller");
    makeScrollable(el);
    const before = {
      overflowY: el.style.overflowY,
      scrollTop: el.scrollTop,
      className: el.className,
      width: el.style.width,
      gutter: el.style.scrollbarGutter,
    };
    fireEvent.scroll(el);
    fireEvent.pointerMove(el, { clientX: 258 });
    act(() => { vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS); });
    expect(el.style.overflowY).toBe(before.overflowY);
    expect(el.scrollTop).toBe(before.scrollTop);
    expect(el.className).toBe(before.className);
    expect(el.style.width).toBe(before.width);
    expect(el.style.scrollbarGutter).toBe(before.gutter);
    // 整个生命周期里只动过 data-scrollbar-visible 这一个属性
    expect(Array.from(el.attributes).map((a) => a.name).sort()).toEqual(
      [SCROLLBAR_AUTOHIDE_ATTR, SCROLLBAR_VISIBLE_ATTR, "data-testid", "style"].sort(),
    );
  });

  it("卸载后不再响应滚动，也不残留定时器", () => {
    const { getByTestId, unmount } = render(<Harness />);
    const el = getByTestId("scroller");
    unmount();
    expect(() => fireEvent.scroll(el)).not.toThrow();
    expect(() => act(() => { vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS * 2); })).not.toThrow();
    expect(vi.getTimerCount()).toBe(0);
  });
});
