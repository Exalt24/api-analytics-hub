/** One request for each thing a page asks this server to do (lib/server/calls.ts). No cookie is read: the key travels in the body. */
import { CALLS } from "@/lib/server/calls";

/** The largest body taken, in characters. A request here is a key, a few fields and at most the name of an attachment. */
const BODY_MAX = 100_000;

const refuse = (status: number, error: string) => Response.json({ error }, { status });

/** The database stores no NUL character and no half of a surrogate pair, and would answer either with a failure that reads as ours. */
const UNSAVABLE = "What was sent holds a character that cannot be saved. Type that box again instead of pasting it, then send it.";

const holdsUnsavable = (value: unknown): boolean =>
  typeof value === "string" ? value.includes("\u0000") || /\p{Cs}/u.test(value) : value !== null && typeof value === "object" && Object.values(value).some(holdsUnsavable);

export async function POST(request: Request, context: { params: Promise<{ name: string }> }) {
  const { name } = await context.params;
  if (!Object.hasOwn(CALLS, name)) return refuse(404, "not found");
  // a form on another site cannot send this type without asking first, and is not answered
  // COPY-OK: an answer to a program, never shown on a page
  if (!request.headers.get("content-type")?.startsWith("application/json")) return refuse(415, "send JSON");
  const text = await request.text();
  if (text.length > BODY_MAX) return refuse(413, "too large");
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    // COPY-OK: an answer to a program, never shown on a page
    return refuse(400, "not JSON");
  }
  // "account" takes only a key, which is hashed and never stored, and answers about the key
  const answer = name !== "account" && holdsUnsavable(raw) ? { ok: false, code: "invalid_input", message: UNSAVABLE } : await CALLS[name](raw);
  return Response.json(answer, { headers: { "Cache-Control": "no-store" } });
}
