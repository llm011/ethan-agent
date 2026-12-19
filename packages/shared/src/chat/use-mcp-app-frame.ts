import { useCallback, useEffect, useRef } from "react";
import type { RefObject } from "react";

/**
 * MCP App iframe（srcdoc + sandbox="allow-scripts"）的数据握手 hook。
 *
 * 背景：
 * - JSX 直接写 srcDoc 时，React 在 commit 阶段就设置了内容，而 useEffect
 *   里才注册 load/message 监听，可能错过 srcdoc 的 load 事件；
 * - sandbox 不带 allow-same-origin 时 iframe 是 opaque origin，
 *   iframe.contentDocument 为 null，旧的 readyState 兜底永远失效；
 * - 结果父端错过 ready/load 后不再发 init，模板一直停在 "waiting for data..."。
 *
 * 因此这里统一采用「先挂监听，再命令式设置 srcdoc」的时序：
 * 1. 注册 window message 与 iframe load 监听；
 * 2. 再赋值 iframe.srcdoc；
 * 3. 模板脚本注册完 message 监听后会 postMessage({method:"ready"})，
 *    收到 ready（或 iframe load）即发送 JSON-RPC init；
 * 4. 300ms / 1200ms 兜底重发，模板侧按配置签名幂等去重；
 * 5. data 变化且 frame 已就绪时补发。
 */
export interface UseMcpAppFrameOptions {
  /** 模板 HTML；为 null 时不渲染/不初始化 iframe。 */
  html: string | null;
  /** 要通过 init 注入的 params（通常是 { chartConfig: ... }）。 */
  data: unknown;
}

export interface UseMcpAppFrameResult {
  iframeRef: RefObject<HTMLIFrameElement | null>;
}

const INIT_METHOD = "init";
const READY_METHOD = "ready";

export function useMcpAppFrame({ html, data }: UseMcpAppFrameOptions): UseMcpAppFrameResult {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const dataRef = useRef<unknown>(data);
  dataRef.current = data;
  const readyRef = useRef(false);

  const sendInit = useCallback(() => {
    const iframe = iframeRef.current;
    const win = iframe?.contentWindow;
    if (!win) return false;
    const params = dataRef.current ?? {};
    win.postMessage(
      { jsonrpc: "2.0", method: INIT_METHOD, params },
      "*",
    );
    return true;
  }, []);

  // data 引用变化时，若 frame 已完成握手则补发最新数据。
  useEffect(() => {
    if (readyRef.current) sendInit();
  }, [data, sendInit]);

  useEffect(() => {
    const iframe = iframeRef.current;
    if (!iframe || html === null) return;

    readyRef.current = false;
    let disposed = false;
    const timers: ReturnType<typeof setTimeout>[] = [];

    const handleMessage = (event: MessageEvent) => {
      // 只接受来自当前 iframe 的消息（opaque origin 下 event.origin 是 "null"，不能按 origin 校验）。
      if (event.source !== iframe.contentWindow) return;
      const msg = event.data as { method?: string } | null;
      if (msg && typeof msg === "object" && msg.method === READY_METHOD) {
        readyRef.current = true;
        sendInit();
      }
    };

    const handleLoad = () => {
      // 旧模板可能没有 ready 握手；load 时其内联脚本已执行、监听已注册。
      readyRef.current = true;
      sendInit();
    };

    window.addEventListener("message", handleMessage);
    iframe.addEventListener("load", handleLoad);

    // 关键时序：监听注册完成后再写入 srcdoc，确保不会错过 ready/load。
    iframe.srcdoc = html;

    // 兜底：ready/load 因任何异常路径未触发时仍尝试投递；模板侧幂等。
    timers.push(setTimeout(() => !disposed && sendInit(), 300));
    timers.push(setTimeout(() => !disposed && sendInit(), 1200));

    return () => {
      disposed = true;
      timers.forEach(clearTimeout);
      window.removeEventListener("message", handleMessage);
      iframe.removeEventListener("load", handleLoad);
    };
  }, [html, sendInit]);

  return { iframeRef };
}
