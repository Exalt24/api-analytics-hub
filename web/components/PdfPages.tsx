"use client";

import { useSyncExternalStore } from "react";

const never = () => () => {};

/** The PDF on the page where the browser can draw one. Most phone browsers cannot, and the box held open for it was a screen of nothing. */
export function PdfPages({ src, name }: { src: string; name: string }) {
  const cannot = useSyncExternalStore(never, () => navigator.pdfViewerEnabled === false, () => false);
  const words = <p className="muted">This screen cannot show the pages here. Open the document with the link above.</p>;
  if (cannot) return words;
  return (
    <object className="document" data={src} type="application/pdf" aria-label={`The pages of ${name}`}>
      {words}
    </object>
  );
}
