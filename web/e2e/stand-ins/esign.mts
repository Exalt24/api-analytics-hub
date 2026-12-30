/**
 * A stand-in for the backend's signing routes (app/api/esign.py), for the browser test of the client portal. It is a script, not the backend: one request that can be
 * signed with its signer's name, and one whose service always fails, so the portal's answer to an outage can be seen. The real rules are tested in Python against
 * Postgres (tests/test_esign_*.py).
 *
 * Run: node e2e/stand-ins/esign.mts (PORT, default 4012). Needs Node 22.18 or newer.
 */
import http from "node:http";

const PENDING = "11111111-1111-4111-8111-111111111111";
const DOWN = "22222222-2222-4222-8222-222222222222";
/** A request nobody signs, so a refused signature can be tried whatever ran before. */
const OPEN = "33333333-3333-4333-8333-333333333333";
const SIGNER = "Dana Whitfield";
let signedAt: string | null = null;

const request = () => ({
  id: PENDING,
  document_name: "Service terms.txt",
  document_sha256: "a".repeat(64),
  document_bytes: 12,
  signer_name: SIGNER,
  signer_email: "dana@example.com",
  status: signedAt ? "signed" : "pending",
  created_at: "2026-11-20T08:00:00.000000Z",
  expires_at: "2030-01-01T08:00:00.000000Z",
  signed_at: signedAt,
  consent_version: "v1",
  consent_text: "I agree to sign this document electronically.",
  signature: signedAt ? { id: "s1", signed_at: signedAt, signature_hash: "b".repeat(64), signer_name_typed: SIGNER } : null,
});

const json = (res: http.ServerResponse, status: number, body: unknown) => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(body));

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://stand-in");
  if (url.pathname === "/__health") return res.writeHead(200).end("ok");
  if (!req.headers.authorization?.startsWith("Bearer aah_test_")) return json(res, 401, { detail: "no key" });
  if (url.pathname === "/api/esign/requests") return json(res, 200, { requests: [request()] });
  const [, , , , id, action] = url.pathname.split("/");
  if (id === DOWN) return json(res, 503, { detail: "OperationalError" });
  if (id === OPEN && !action) return json(res, 200, { ...request(), id: OPEN, status: "pending", signed_at: null, signature: null });
  if (id === OPEN && action === "document") return res.writeHead(200, { "content-disposition": 'attachment; filename="Service terms.txt"' }).end("the terms\n");
  if (id === OPEN && action === "sign") return json(res, 422, { detail: "the typed name is not the signer's name" });
  if (id !== PENDING) return json(res, 404, { detail: "signing request not found" });
  if (!action) return json(res, 200, request());
  if (action === "document") return res.writeHead(200, { "content-disposition": 'attachment; filename="Service terms.txt"' }).end("the terms\n");
  if (action === "certificate") return res.writeHead(200, { "content-type": "text/plain" }).end("SIGNATURE CERTIFICATE\n");
  if (action === "sign") {
    let body = "";
    for await (const chunk of req) body += chunk;
    if ((JSON.parse(body) as { typed_name: string }).typed_name !== SIGNER) return json(res, 422, { detail: "the typed name is not the signer's name" });
    signedAt = "2026-11-21T09:30:00.000000Z";
    return json(res, 200, { request_id: PENDING, signature_id: "s1", signed_at: signedAt, signature_hash: "b".repeat(64), replayed: false });
  }
  return json(res, 404, { detail: "not found" });
});

server.listen(Number(process.env.PORT ?? 4012), "127.0.0.1");
