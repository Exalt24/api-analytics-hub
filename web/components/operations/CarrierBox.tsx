"use client";

import { useEffect, useRef, useState } from "react";
import { api, errorText, type Carrier } from "@/lib/api";
import { announce } from "@/lib/announce";
import { redraft } from "@/lib/drafts";
import { focusOn } from "@/lib/focus";
import { UNREACHED } from "./shared";

/** The carrier code of a shipment. A name typed into it is looked up in 17TRACK's list, and picking a match puts its code in the box. */
export function CarrierBox({ label }: { label: string }) {
  const box = useRef<HTMLInputElement>(null);
  const [typed, setTyped] = useState("");
  const [found, setFound] = useState<{ of: string; carriers: Carrier[]; total: number; problem?: string } | null>(null);
  const name = typed.trim();
  const sought = name.length >= 2 && !/^\d+$/.test(name) ? name : "";

  useEffect(() => {
    if (!sought) return;
    let current = true;
    // a name is typed letter by letter: only the one that stops is asked for
    const wait = window.setTimeout(() => {
      api
        .carriers(sought)
        .then((answer) => {
          if (!current) return;
          setFound({ of: sought, ...answer });
          announce(answer.total === 0 ? "No carrier has that name." : `${answer.total} ${answer.total === 1 ? "carrier" : "carriers"} found below the box.`);
        })
        .catch((err) => {
          if (current) setFound({ of: sought, carriers: [], total: 0, problem: errorText(err, UNREACHED) });
        });
    }, 300);
    return () => {
      current = false;
      window.clearTimeout(wait);
    };
  }, [sought]);

  const pick = (carrier: Carrier) => {
    const input = box.current;
    if (!input) return;
    input.value = String(carrier.code);
    setTyped("");
    focusOn(input);
    redraft(input.form);
    announce(`${carrier.name}, code ${carrier.code}, is in the box.`);
  };

  const shown = sought && found?.of === sought ? found : null;
  return (
    <>
      <label className="field">
        {label}
        <input ref={box} name="carrier" autoComplete="off" maxLength={64} onInput={(e) => setTyped(e.currentTarget.value)} />
      </label>
      {shown ? (
        // on its own line: beside the box, in a row aligned by its bottom edge, a long list pushed the box down the screen while it was typed in
        <div className="small under">
          {shown.problem ? <p className="bad">{shown.problem}</p> : null}
          {!shown.problem && shown.total === 0 ? <p className="muted">No carrier has that name.</p> : null}
          {shown.carriers.length > 0 ? (
            <ul aria-label={`Carriers named like ${shown.of}`}>
              {shown.carriers.map((carrier) => (
                <li key={carrier.code}>
                  <button type="button" className="linkish" onClick={() => pick(carrier)}>
                    {carrier.name}
                    {carrier.country ? ` (${carrier.country})` : ""}: {carrier.code}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
          {shown.total > shown.carriers.length ? <p className="muted">{shown.total - shown.carriers.length} more. Type more of the name.</p> : null}
        </div>
      ) : null}
    </>
  );
}
