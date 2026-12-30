/** Hands a base64 file to the browser as a download. Browser only. */
export function saveFile(base64: string, filename: string, mimeType: string): void {
  saveBlob(new Blob([Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))], { type: mimeType }), filename);
}

/** The same for text the page made itself. */
export function saveText(text: string, filename: string, mimeType: string): void {
  saveBlob(new Blob([text], { type: mimeType }), filename);
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
