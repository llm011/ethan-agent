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
