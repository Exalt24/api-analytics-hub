import { fetchDocument, isRequestId } from "@/lib/esign";
import { refusalPage } from "@/lib/portal";
import { portalKey } from "@/lib/server/portal-key";

/**
 * The document as the client reads it, fetched from the backend with the portal key (which stays on the server). Without a key for this portal, or for a request that is not
 * this tenant's, the answer is the same empty 404, so the route says nothing about which ids exist. When the document cannot be fetched for any other reason the client is
 * told so, with a way to try again: an empty error there reads as a document that does not exist.
 */
export async function GET(_request: Request, { params }: { params: Promise<{ slug: string; id: string }> }): Promise<Response> {
  const { slug, id } = await params;
  const notFound = () => new Response(null, { status: 404 });
  if (!isRequestId(id)) return notFound();
  const later = () => refusalPage(503, "The document could not be fetched just now. Do not sign before you have read it.", `/sign/${id}/document`);
  const { key, access } = await portalKey(slug);
  if (!access.ok) return access.status === 503 ? later() : notFound();
  const upstream = await fetchDocument(key, id);
  if (!upstream.ok) return [401, 403, 404].includes(upstream.status) ? notFound() : later();
  return new Response(upstream.res.body, {
    status: 200,
    headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": upstream.res.headers.get("content-disposition") ?? "attachment",
      "X-Document-SHA256": upstream.res.headers.get("x-document-sha256") ?? "",
      "Cache-Control": "no-store",
    },
  });
}
