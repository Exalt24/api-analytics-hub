// Calls the Base44 function once from Node 20 or newer, with a made-up signed-in user. scripts/session_confirm_demo.py runs this.
//   SESSION_SERVICE_URL=... SESSION_SERVICE_TOKEN=... node examples/session-confirm/run-once.mjs '{"session_id":"s1",...}'
import { makeHandler } from "./base44-confirm-session.js";

const handler = makeHandler({ authorize: async () => ({ email: "staff@example.test" }) });
const response = await handler(new Request("http://localhost/functions/confirmSession", { method: "POST", body: process.argv[2] }));
console.log(response.status, await response.text());
process.exitCode = response.ok ? 0 : 1;
