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

type NamedConnection = { id: string; platform: string; display_name?: string | null; external_account: string };

const filePart = (words: string) => words.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

/** The chosen store as a part of a file name, so that one store's figures are never taken for all of them, or for another's. Empty when all are shown. */
export function connectionSlug(connections: NamedConnection[], selected: string | null): string {
  if (!selected) return "";
  const chosen = connections.find((c) => c.id === selected);
  if (!chosen) return "one-connection-";
  const name = filePart(chosen.display_name ?? "") || filePart(chosen.external_account);
  return `${filePart(chosen.platform)}-${name}-`;
}
