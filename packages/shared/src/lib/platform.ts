/** 平台判断小工具：决定「发送」的快捷键提示（macOS/iOS 用 Cmd+Enter，其余 Ctrl+Enter）。 */

/** 是否 Apple 平台（macOS / iOS）。服务端渲染或拿不到 navigator 时按非 Apple 处理。 */
export function isApplePlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  const platform = navigator.platform || "";
  const ua = navigator.userAgent || "";
  return /Mac|iPhone|iPad|iPod/i.test(platform) || /Macintosh|Mac OS X|iPhone|iPad|iPod/i.test(ua);
}

/** 发送快捷键文案：Apple 平台为 Cmd+Enter，其他平台为 Ctrl+Enter。 */
export function sendShortcutLabel(): "Cmd+Enter" | "Ctrl+Enter" {
  return isApplePlatform() ? "Cmd+Enter" : "Ctrl+Enter";
}

/** 判断键盘事件是否为发送组合键（Cmd+Enter / Ctrl+Enter，IME 组合中与 Shift+Enter 除外）。 */
export function isSendShortcut(event: {
  key: string;
  shiftKey: boolean;
  metaKey: boolean;
  ctrlKey: boolean;
  nativeEvent: { isComposing: boolean };
}): boolean {
  return (
    event.key === "Enter" &&
    !event.shiftKey &&
    !event.nativeEvent.isComposing &&
    (event.metaKey || event.ctrlKey)
  );
}
