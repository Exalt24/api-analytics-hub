/**
 * A read that failed, as the words in its alert, for the places that offer to ask again.
 *
 * An alert that already holds a sentence does not change when the same sentence is set into it, so a second failure is read out by nobody: the
 * person cannot tell it from a read still on its way. A failure the person asked about (`asked`) that reads as the one on screen is said. A
 * read the page makes by itself (a poll, a first load) is left to the alert.
 */
import { useCallback, useRef, useState } from "react";
import { announce } from "@/lib/announce";

export function useFailure() {
  const [words, setWords] = useState<string | null>(null);
  const shown = useRef<string | null>(null);
  const set = useCallback((next: string | null, asked?: boolean) => {
    if (asked && next !== null && next === shown.current) announce(next);
    shown.current = next;
    setWords(next);
  }, []);
  return [words, set] as const;
}