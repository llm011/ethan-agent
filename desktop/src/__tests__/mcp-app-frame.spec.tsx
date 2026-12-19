import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, act } from "@testing-library/react";
import { useMcpAppFrame } from "@ethan/shared/chat/use-mcp-app-frame";
import type { RefObject } from "react";

/**
 * useMcpAppFrame 时序契约回归：
 * - 必须先注册 load/message 监听，再写 srcdoc（错过 ready/load 是图表空白根因之一）；
 * - 只接受 source 等于当前 iframe.contentWindow 的 ready；
 * - ready / load / 定时兜底 / data 变化都会按最新数据发 init；
 * - cleanup 移除监听并清理定时器，卸载后不再投递。
 *
 * jsdom 对 srcdoc 的 load 时序支持不完整，这里用可控 fake iframe 精确验证 hook 逻辑；
 * 真实浏览器中的端到端绘制由 /tmp/chart-repro Playwright 覆盖。
 */

interface FakeFrame {
  srcdoc: string | null;
  contentWindow: { postMessage: ReturnType<typeof vi.fn> };
  addEventListener: ReturnType<typeof vi.fn>;
  removeEventListener: ReturnType<typeof vi.fn>;
  listeners: Record<string, EventListener>;
  order: string[];
}

function createFakeFrame(order: string[]): FakeFrame {
  const listeners: Record<string, EventListener> = {};
  const frame: FakeFrame = {
    srcdoc: null,
    contentWindow: { postMessage: vi.fn() },
    listeners,
    order,
    addEventListener: vi.fn((type: string, handler: EventListener) => {
      listeners[type] = handler;
      if (type === "load") order.push("add-load-listener");
    }),
    removeEventListener: vi.fn((type: string) => {
      delete listeners[type];
    }),
  };
  Object.defineProperty(frame, "srcdoc", {
    configurable: true,
    get() {
      return this._srcdoc ?? null;
    },
    set(value: string) {
      order.push("set-srcdoc");
      this._srcdoc = value;
    },
  });
  return frame;
}

function Harness({
  html,
  data,
  frame,
}: {
  html: string | null;
  data: unknown;
  frame: FakeFrame;
}) {
  const { iframeRef } = useMcpAppFrame({ html, data });
  return (
    <iframe
      ref={(el) => {
        // 测试用 fake iframe 替换真实节点；hook 只通过 ref 读取 contentWindow/监听。
        (iframeRef as RefObject<HTMLIFrameElement | null>).current =
          el === null ? null : (frame as unknown as HTMLIFrameElement);
      }}
    />
  );
}

function postReady(source: Window) {
  window.dispatchEvent(
    new MessageEvent("message", {
      data: { jsonrpc: "2.0", method: "ready" },
      source: source as MessageEventSource,
    }),
  );
}

describe("useMcpAppFrame", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("先注册 load 监听再写入 srcdoc", () => {
    const order: string[] = [];
    const frame = createFakeFrame(order);
    render(<Harness html="<html></html>" data={{ a: 1 }} frame={frame} />);

    expect(order.indexOf("add-load-listener")).toBeGreaterThanOrEqual(0);
    expect(order.indexOf("set-srcdoc")).toBeGreaterThan(
      order.indexOf("add-load-listener"),
    );
    expect(frame.srcdoc).toBe("<html></html>");
  });

  it("收到来源匹配的 ready 后发送 init，参数为最新 data", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    render(<Harness html="<html></html>" data={{ chartConfig: { id: 1 } }} frame={frame} />);
    post.mockClear();

    act(() => postReady(frame.contentWindow as unknown as Window));

    expect(post).toHaveBeenCalledTimes(1);
    const [message, targetOrigin] = post.mock.calls[0];
    expect(message).toMatchObject({
      jsonrpc: "2.0",
      method: "init",
      params: { chartConfig: { id: 1 } },
    });
    expect(targetOrigin).toBe("*");
  });

  it("忽略来源不是当前 iframe 的消息", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    render(<Harness html="<html></html>" data={{ a: 1 }} frame={frame} />);
    post.mockClear();

    act(() => postReady(window));
    expect(post).not.toHaveBeenCalled();

    act(() =>
      window.dispatchEvent(
        new MessageEvent("message", {
          data: { method: "ready" },
          source: {} as MessageEventSource,
        }),
      ),
    );
    expect(post).not.toHaveBeenCalled();
  });

  it("iframe load 事件也会触发 init", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    render(<Harness html="<html></html>" data={{ a: 1 }} frame={frame} />);
    post.mockClear();

    act(() => {
      frame.listeners.load?.(new Event("load"));
    });
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toMatchObject({ method: "init" });
  });

  it("300ms / 1200ms 兜底各发送一次", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    render(<Harness html="<html></html>" data={{ a: 1 }} frame={frame} />);
    post.mockClear();

    act(() => vi.advanceTimersByTime(300));
    expect(post).toHaveBeenCalledTimes(1);
    act(() => vi.advanceTimersByTime(900));
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("ready 之后 data 变化会补发最新数据", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    const { rerender } = render(
      <Harness html="<html></html>" data={{ v: 1 }} frame={frame} />,
    );
    act(() => postReady(frame.contentWindow as unknown as Window));
    post.mockClear();

    rerender(<Harness html="<html></html>" data={{ v: 2 }} frame={frame} />);

    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0].params).toEqual({ v: 2 });
  });

  it("未 ready 时 data 变化不主动发送，等待握手", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    const { rerender } = render(
      <Harness html="<html></html>" data={{ v: 1 }} frame={frame} />,
    );
    post.mockClear();

    rerender(<Harness html="<html></html>" data={{ v: 2 }} frame={frame} />);
    expect(post).not.toHaveBeenCalled();
  });

  it("cleanup 移除监听、清理定时器，卸载后不再发送", () => {
    const frame = createFakeFrame([]);
    const post = frame.contentWindow.postMessage;
    const { unmount } = render(
      <Harness html="<html></html>" data={{ a: 1 }} frame={frame} />,
    );
    act(() => postReady(frame.contentWindow as unknown as Window));
    post.mockClear();

    unmount();

    expect(frame.removeEventListener).toHaveBeenCalledWith("load", expect.any(Function));
    // window message 监听由 hook 注册，卸载后 ready 不再触发投递
    act(() => postReady(frame.contentWindow as unknown as Window));
    expect(post).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(2000));
    expect(post).not.toHaveBeenCalled();
  });

  it("html 为 null 时不注册任何东西", () => {
    const frame = createFakeFrame([]);
    expect(() => render(<Harness html={null} data={{ a: 1 }} frame={frame} />)).not.toThrow();
    expect(frame.addEventListener).not.toHaveBeenCalled();
  });
});
