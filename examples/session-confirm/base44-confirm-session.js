// A Base44 backend function (base44/functions/confirmSession/entry.js) that asks the service in app/session_confirm.py to send
// the "Confirm your session" text and email. No Twilio or Google secret lives in Base44: only the service's URL and token.
// Written from Base44's backend function documentation and run in Node against the stand-ins (scripts/session_confirm_demo.py);
// it has not been deployed to a Base44 app.

async function base44User(req) {
  const { createClientFromRequest } = await import("npm:@base44/sdk");
  return createClientFromRequest(req).auth.me();
}

// Base44 reads secrets with secrets.get() from base44:runtime, inside the handler; Node uses the environment.
const setting = async (name) => {
  const value = globalThis.Deno ? (await import("base44:runtime")).secrets.get(name) : process.env[name];
  if (!value) throw new Error(`set ${name}`);
  return value;
};

export function makeHandler({ authorize = base44User } = {}) {
  return async function (req) {
    const user = await authorize(req).catch(() => null);
    if (!user) return Response.json({ error: "Unauthorized" }, { status: 401 });
    try {
      // In a real app, load phone, email and start time from your own session entity by id, so a signed-in user cannot text anyone.
      const { session_id, phone, email, starts } = await req.json();
      const response = await fetch(new URL("/confirm-session", await setting("SESSION_SERVICE_URL")), {
        method: "POST",
        headers: { authorization: `Bearer ${await setting("SESSION_SERVICE_TOKEN")}`, "content-type": "application/json" },
        body: JSON.stringify({ session_id, phone, email, starts }),
        signal: AbortSignal.timeout(30_000),
      });
      // Calling again with the same session_id is safe: the service returns the record and sends nothing new.
      return Response.json(await response.json(), { status: response.status });
    } catch (error) {
      return Response.json({ error: `confirmation not requested: ${error.message}` }, { status: 502 });
    }
  };
}

export default makeHandler();
