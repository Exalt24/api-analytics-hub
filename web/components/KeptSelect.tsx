"use client";

/**
 * A drop-down that keeps what was picked. An entry taken away while the boxes are open stays, marked: a browser left without the picked one takes
 * the first in its place, and a text or a post then goes somewhere nobody chose.
 */
import { useLayoutEffect, useRef, type SelectHTMLAttributes } from "react";

export type Choice = { value: string; label: string };

export function KeptSelect({ choices, gone = "removed", onChange, ...rest }: { choices: Choice[]; gone?: string } & SelectHTMLAttributes<HTMLSelectElement>) {
  const offered = useRef(new Map<string, string>());
  for (const choice of choices) offered.current.set(choice.value, choice.label);
  const now = new Set(choices.map((choice) => choice.value));
  const box = useRef<HTMLSelectElement>(null);
  // a kept draft named something no longer offered (lib/drafts.ts): nothing is picked, also once the list grows
  useLayoutEffect(() => {
    if (box.current?.dataset.nothing) box.current.selectedIndex = -1;
  });
  return (
    <select
      {...rest}
      ref={box}
      onChange={(e) => {
        delete e.currentTarget.dataset.nothing;
        onChange?.(e);
      }}
    >
      {[...offered.current].map(([value, label]) => (
        <option key={value} value={value}>
          {value === "" || now.has(value) ? label : `${label} (${gone})`}
        </option>
      ))}
    </select>
  );
}
