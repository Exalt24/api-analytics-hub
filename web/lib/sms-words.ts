/** What the texting states and reasons of app/smsgate are called on screen. */
const STATES: Record<string, string> = {
  queued: "waiting to be sent",
  sending: "being sent",
  sent: "sent",
  delivered: "delivered",
  undelivered: "not delivered",
  dead: "not sent",
  unknown: "may have been sent",
};

export const smsState = (state: string): string => STATES[state] ?? state;

const REASONS: Record<string, string> = {
  opted_out: "they replied STOP",
  asked_to_stop: "your team recorded that they asked to stop",
  agreement_removed: "their agreement was removed",
  held_too_long: "no provider could take it within 12 hours",
  erased: "they asked to be erased",
  provider_unreachable: "the texting provider cannot be reached, so it will be tried again",
  quiet_hours: "waiting for the morning where they are",
};

/** The reason beside a text, in words. The provider's own codes are not shown: what matters is whether it went and whether it will be tried again. */
export function smsReason(detail: string, state: string): string {
  if (!detail) return "";
  const known = REASONS[detail];
  if (known) return known;
  if (detail.startsWith("rejected by")) return "the texting provider refused it";
  if (detail.startsWith("gave up")) return "the texting provider kept failing";
  if (state === "undelivered") return "the phone network could not deliver it";
  if (state === "unknown") return "no answer came back from the texting provider";
  if (state === "queued" || state === "sending") return "the texting provider was busy, so it will be tried again";
  return "";
}
