"use client";

/** One section tells another that what it read is out of date: a shipment followed changes what a dispute still needs, and a tool connected what each can do. */
import { useEffect, useRef } from "react";

export type Topic = "shipments" | "tools" | "connected";

export const changed = (topic: Topic) => window.dispatchEvent(new Event(`hub:${topic}`));

export function useChangedElsewhere(topic: Topic, reload: () => unknown) {
  const latest = useRef(reload);
  latest.current = reload;
  useEffect(() => {
    const read = () => void latest.current();
    window.addEventListener(`hub:${topic}`, read);
    return () => window.removeEventListener(`hub:${topic}`, read);
  }, [topic]);
}
