import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { createElement } from "react";
import { MessageList } from "@/components/chat/message-list";
import {
  SCROLLBAR_AUTOHIDE_ATTR,
  SCROLLBAR_HIDE_DELAY_MS,
  SCROLLBAR_VISIBLE_ATTR,
  useScrollbarAutoHide,
} from "@ethan/shared/lib/scrollbar-autohide";
import type { Message } from "@ethan/shared/chat/types";

// 对话区滚动条自动隐藏的契约（竖向 + 横向）：
//   1) 消息列表容器自己带 data-scrollbar-autohide，且原有的 scrollRef（跟随滚动 / 查找定位）
//      仍然生效——两个 ref 合并后都要挂上；
//   2) 容器内 markdown 渲染出的横向滚动容器（.table-wrapper / code block 的 <pre>）
//      带标记，由对话容器的事件委托驱动：它们的 scroll 事件（不冒泡）也能翻转显隐属性；
//   3) 没带标记的后代不参与，滚动它们不会给对话容器或自己乱加属性；
//   4) 显隐只改 data-scrollbar-visible，不改布局。
//
// MessageBubble 依赖 markdown/katex 等一大坨，这里替换成极简替身（与 scroll-follow 一致）。
vi.mock("@/components/chat/message-bubble", () => ({
  MessageBubble: ({ msg }: { msg: Message }) =>
    createElement("div", { className: "bubble" }, String(msg.content)),
}));

function msg(id: number, role: "user" | "assistant", content?: string): Message {
  return { id, role, content: content ?? `m${id}` } as Message;
}

function conversation(turns: number): Message[] {
  const out: Message[] = [];
  for (let i = 0; i < turns; i++) {
    out.push(msg(i * 2, "user"));
    out.push(msg(i * 2 + 1, "assistant"));
  }
  return out;
}

function scrollerOf(container: HTMLElement): HTMLElement {
  const el = container.querySelector("[data-scrollbar-autohide]") as HTMLElement | null;
  expect(el).toBeTruthy();
  return el!;
}

function visible(el: HTMLElement): boolean {
  return el.getAttribute(SCROLLBAR_VISIBLE_ATTR) === "true";
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() {
        return [];
      }
    },
  );
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
    // 同步执行，别让跟随滚动挂在未定的 rAF 上干扰断言。
    cb(0);
    return 0;
  });
  vi.stubGlobal("cancelAnimationFrame", () => {});
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("MessageList 对话消息流的滚动条", () => {
  it("消息容器带 data-scrollbar-autohide 标记，初始隐藏", () => {
    const { container } = render(<MessageList messages={conversation(5)} streaming={false} />);
    const scroller = scrollerOf(container);
    expect(scroller.hasAttribute(SCROLLBAR_AUTOHIDE_ATTR)).toBe(true);
    expect(visible(scroller)).toBe(false);
    // 原生滚动条槽位保留：容器仍是 overflow-y-auto，没有被改成 scrollbar-width:none
    expect(scroller.className).toContain("overflow-y-auto");
  });

  it("滚动 → 显示，停止后 HIDE_DELAY 隐藏（合并两个 ref 后原 scrollRef 仍可用）", () => {
    const { container } = render(<MessageList messages={conversation(5)} streaming={false} />);
    const scroller = scrollerOf(container);
    fireEvent.scroll(scroller);
    expect(visible(scroller)).toBe(true);
    act(() => {
      vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS - 1);
    });
    expect(visible(scroller)).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(visible(scroller)).toBe(false);
  });
});

describe("useScrollbarAutoHide：委托驱动对话内的横向滚动容器", () => {
  function DelegateHarness() {
    const ref = useScrollbarAutoHide<HTMLDivElement>({ delegate: true });
    return (
      <div ref={ref} data-scrollbar-autohide data-testid="flow" style={{ overflowY: "auto" }}>
        <div className="table-wrapper" data-scrollbar-autohide data-testid="table" style={{ overflowX: "auto" }}>
          <table />
        </div>
        <pre data-scrollbar-autohide data-testid="code" style={{ overflowX: "auto" }} />
        <div data-testid="plain" style={{ overflowX: "auto" }} />
      </div>
    );
  }

  it("后代滚动容器的 scroll 事件（不冒泡）会经由捕获阶段翻转它自己的显隐属性", () => {
    const { getByTestId } = render(<DelegateHarness />);
    const flow = getByTestId("flow");
    const table = getByTestId("table");
    const code = getByTestId("code");
    expect(visible(table)).toBe(false);
    // 子元素上的 scroll 不冒泡，但合成事件的派发路径会经过祖先的捕获监听
    fireEvent.scroll(table);
    expect(visible(table)).toBe(true);
    // 只影响被滚动的那个后代，不误伤别的后代或祖先
    expect(visible(code)).toBe(false);
    expect(visible(flow)).toBe(false);
    act(() => {
      vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS);
    });
    expect(visible(table)).toBe(false);

    fireEvent.scroll(code);
    expect(visible(code)).toBe(true);
    expect(visible(table)).toBe(false);
  });

  it("没有 data-scrollbar-autohide 标记的后代不参与（懒挂监听时已过滤）", () => {
    const { getByTestId } = render(<DelegateHarness />);
    const plain = getByTestId("plain");
    fireEvent.scroll(plain);
    // 不写显隐属性，也不连带让祖先显示
    expect(plain.hasAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe(false);
    expect(visible(getByTestId("flow"))).toBe(false);
  });

  it("祖先自己滚动照常自动隐藏（delegate 不影响自身）", () => {
    const { getByTestId } = render(<DelegateHarness />);
    const flow = getByTestId("flow");
    fireEvent.scroll(flow);
    expect(visible(flow)).toBe(true);
    act(() => {
      vi.advanceTimersByTime(SCROLLBAR_HIDE_DELAY_MS);
    });
    expect(visible(flow)).toBe(false);
  });

  it("挂载时就接管已存在的带标记后代（初始即隐藏，不必等第一次滚动）", () => {
    const { getByTestId } = render(<DelegateHarness />);
    // 两个带标记的后代在挂载时都应已写 "false"（样式据此画透明滑块）
    expect(getByTestId("table").getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
    expect(getByTestId("code").getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
    // 无标记的后代不被碰
    expect(getByTestId("plain").hasAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe(false);
  });

  it("流式新增的带标记后代被 MutationObserver 接管", async () => {
    function StreamingHarness({ extra }: { extra: boolean }) {
      const ref = useScrollbarAutoHide<HTMLDivElement>({ delegate: true });
      return (
        <div ref={ref} data-scrollbar-autohide data-testid="flow">
          {extra && <pre data-scrollbar-autohide data-testid="late" />}
        </div>
      );
    }
    const { getByTestId, rerender } = render(<StreamingHarness extra={false} />);
    rerender(<StreamingHarness extra />);
    // MutationObserver 是微任务：等它跑完
    await act(async () => {
      await Promise.resolve();
    });
    const late = getByTestId("late");
    expect(late.getAttribute(SCROLLBAR_VISIBLE_ATTR)).toBe("false");
    fireEvent.scroll(late);
    expect(visible(late)).toBe(true);
  });
});

describe("没有被驱动的带标记元素保持默认（不会永久透明）", () => {
  it("没有 delegate 祖先时，带标记的容器不写 data-scrollbar-visible（样式回落默认色）", () => {
    // 阅读模式 / 分享页里的 .table-wrapper 与代码块带标记，但那里没有对话容器
    // 的 delegate 驱动：此时不应出现 data-scrollbar-visible，否则 CSS 会把滑块
    // 画成永久透明。
    const { container } = render(
      <div>
        <div className="table-wrapper" data-scrollbar-autohide data-testid="t" />
        <pre data-scrollbar-autohide data-testid="p" />
      </div>,
    );
    expect(container.querySelector("[data-scrollbar-visible]")).toBeNull();
  });
});

describe("共享 CodeBlock 的 pre 是横向滚动容器并带标记", () => {
  it("CodeBlock 渲染出的 <pre> 带 data-scrollbar-autohide（横向滚动条自动隐藏）", async () => {
    // 代码块是横向溢出的主要来源；标记加在 SyntaxHighlighter 的 <pre> 上，
    // 对话容器的 delegate 才能接管它。
    const { CodeBlock } = await import("@ethan/shared/components/code-block");
    const { container } = render(<CodeBlock language="ts" code={"const a = 1;\n"} />);
    const pre = container.querySelector("pre") as HTMLElement;
    expect(pre).toBeTruthy();
    expect(pre.hasAttribute(SCROLLBAR_AUTOHIDE_ATTR)).toBe(true);
  });
});

describe("共享 CodeBlock 的 pre 是横向滚动容器并带标记", () => {
  it("CodeBlock 渲染出的 <pre> 带 data-scrollbar-autohide（横向滚动条自动隐藏）", async () => {
    // 代码块是横向溢出的主要来源；标记加在 SyntaxHighlighter 的 <pre> 上，
    // 对话容器的 delegate 才能接管它。
    const { CodeBlock } = await import("@ethan/shared/components/code-block");
    const { container } = render(<CodeBlock language="ts" code={"const a = 1;\n"} />);
    const pre = container.querySelector("pre") as HTMLElement;
    expect(pre).toBeTruthy();
    expect(pre.hasAttribute(SCROLLBAR_AUTOHIDE_ATTR)).toBe(true);
  });
});
