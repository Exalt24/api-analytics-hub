import { fetchDocument, isPdf, isRequestId } from "@/lib/esign";
import { DOWNLOADS_OFF } from "@/lib/key-limits";
import { refusalPage, signInFirst } from "@/lib/portal";
import { portalKey } from "@/lib/server/portal-key";

/**
 * The document as the client reads it, fetched from the backend with the portal key (which stays on the server). For a request that is not this tenant's the answer is an
 * empty 404, so the route says nothing about which ids exist. Without a key for this portal the client is told to sign in, and when the document cannot be fetched for any
 * other reason they are told so, with a way to try again: an empty error there reads as a document that does not exist.
 */
export async function GET(request: Request, { params }: { params: Promise<{ slug: string; id: string }> }): Promise<Response> {
  const { slug, id } = await params;
  const notFound = () => new Response(null, { status: 404 });
  if (!isRequestId(id)) return notFound();
  const later = () => refusalPage(503, "The document could not be fetched just now. Do not sign before you have read it.", `/sign/${id}/document`);
  const { key, access } = await portalKey(slug);
  // answered before the request is looked up, so it is the same for every id and names none that exists
  if (!access.ok) return access.status === 503 ? later() : signInFirst(id);
  if (access.principal?.downloads === false) return refusalPage(403, DOWNLOADS_OFF, "/");
  const upstream = await fetchDocument(key, id);
  if (!upstream.ok) return [401, 403, 404].includes(upstream.status) ? notFound() : later();
  const disposition = upstream.res.headers.get("content-disposition") ?? "attachment";
  // asked for to be read: only a PDF is opened in the browser, whatever the file is called; anything else is still a download
  let body: BodyInit | null = upstream.res.body;
  let read = false;
  if (new URL(request.url).searchParams.has("view")) {
    const bytes = new Uint8Array(await upstream.res.arrayBuffer());
    read = isPdf(bytes);
    body = bytes;
  }
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": read ? "application/pdf" : "application/octet-stream",
      "Content-Disposition": read ? disposition.replace(/^attachment/, "inline") : disposition,
      "X-Document-SHA256": upstream.res.headers.get("x-document-sha256") ?? "",
      "Cache-Control": "no-store",
    },
  });
}
