"use client";

/**
 * Times on the reader's own clock, for pages the server draws. The server does not know that clock, so the page arrives saying UTC and is put into the
 * reader's zone once it is in the browser. A deadline read as a UTC date cost a signer west of Greenwich the last evening.
 */
import { useSyncExternalStore } from "react";
import { signingDates, signingOutcome } from "@/lib/esign";
import { moment, utcStamp } from "@/lib/messages";

const never = () => () => undefined;

function useStamp(): (iso: string) => string {
  const inBrowser = useSyncExternalStore(never, () => true, () => false);
  return inBrowser ? moment : utcStamp;
}

export function LocalTime({ iso }: { iso: string }) {
  return useStamp()(iso);
}

export function SigningDates({ request }: { request: Parameters<typeof signingDates>[0] }) {
  return signingDates(request, useStamp());
}

export function SigningOutcome({ request }: { request: Parameters<typeof signingOutcome>[0] }) {
  return signingOutcome(request, useStamp());
}
