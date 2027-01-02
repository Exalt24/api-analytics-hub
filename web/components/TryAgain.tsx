"use client";

import { useState } from "react";
import { Waiting } from "@/components/Waiting";

/** "Try again" that says it is asking until the answer is back, so a slow server never looks like a dead button. */
export function TryAgain({ press }: { press: () => Promise<unknown> }) {
  const [asking, setAsking] = useState(false);
  return (
    <>
      <button
        type="button"
        className="linkish"
        aria-disabled={asking || undefined}
        onClick={() => {
          if (asking) return;
          setAsking(true);
          void press().finally(() => setAsking(false));
        }}
      >
        Try again
      </button>
      {asking ? <Waiting what="Loading" /> : null}
    </>
  );
}
