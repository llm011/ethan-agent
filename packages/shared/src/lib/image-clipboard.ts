// Decode synchronously so Safari/WKWebView retains the click's user activation.
export function pngDataUrlToBlob(dataUrl: string): Blob {
  const prefix = "data:image/png;base64,";
  if (!dataUrl.startsWith(prefix)) throw new Error("Expected a PNG data URL");
  const binary = atob(dataUrl.slice(prefix.length));
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
  return new Blob([bytes], { type: "image/png" });
}

export function copyPngToBrowserClipboard(dataUrl: string): Promise<void> {
  if (typeof ClipboardItem === "undefined" || !navigator.clipboard?.write) {
    return Promise.reject(new Error("Image clipboard requires HTTPS or localhost and browser support"));
  }
  const blob = pngDataUrlToBlob(dataUrl);
  return navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
}
