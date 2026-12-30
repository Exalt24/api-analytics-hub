"use client";

import { useState } from "react";
import { announce } from "@/lib/announce";

type Props = {
  /** What goes to the clipboard. */
  text: string;
  /** The button's full name, said by a screen reader. */
  label: string;
  /** The words on the button. */
  children: string;
  done: string;
  failed: string;
};

/** A button that copies, and says beside itself whether it did: what is shown once must not be taken for copied when it was not. */
export function CopyButton({ text, label, children, done, failed }: Props) {
  // COPY-OK: code, not screen text
  const [said, setSaid] = useState<{ text: string; ok: boolean } | null>(null);
  const copy = async () => {
    let ok = true;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      ok = false;
    }
    setSaid({ text, ok });
    announce(ok ? done : failed);
  };
  return (
    <>
      <button type="button" className="linkish" aria-label={label} onClick={() => void copy()}>
        {children}
      </button>
      {said?.text === text ? <span className={said.ok ? "copy-said muted small" : "copy-said bad small"}> {said.ok ? done : failed}</span> : null}
    </>
  );
}
