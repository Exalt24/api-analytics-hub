import { useEffect, useRef } from "react";
import { writesGoing } from "./writes";

/** A change sent from a page that was then left may still be on its way when one is opened: when it ends, what is on the screen is read again. */
export function useLateWrites(reload: () => unknown) {
  const again = useRef(reload);
  again.current = reload;
  useEffect(() => {
    const going = writesGoing();
    if (going.length === 0) return;
    let left = false;
    void Promise.allSettled(going).then(() => {
      if (!left) again.current();
    });
    return () => {
      left = true;
    };
  }, []);
}
