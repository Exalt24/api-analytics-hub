import { fetchCertificate, isRequestId } from "@/lib/esign";
import { refusalPage, signInFirst } from "@/lib/portal";
import { portalKey } from "@/lib/server/portal-key";

/** The signer's own copy of the completion certificate: text to read and keep, or with ?format=json the data that can be checked again. */
export async function GET(request: Request, { params }: { params: Promise<{ slug: string; id: string }> }): Promise<Response> {
  const { slug, id } = await params;
  const notFound = () => new Response(null, { status: 404 });
  if (!isRequestId(id)) return notFound();
  const format = new URL(request.url).searchParams.get("format") === "json" ? ("json" as const) : ("text" as const);
  const later = () => refusalPage(503, "The certificate could not be fetched just now.", `/sign/${id}/certificate?format=${format}`);
  const { key, access } = await portalKey(slug);
  // answered before the request is looked up, so it is the same for every id and names none that exists
  if (!access.ok) return access.status === 503 ? later() : signInFirst(id);
  const upstream = await fetchCertificate(key, id, format);
  if (!upstream.ok) {
    if (upstream.status === 409) return refusalPage(409, "There is a certificate once the document is signed.", `/sign/${id}`);
    return [401, 403, 404].includes(upstream.status) ? notFound() : later();
  }
  return new Response(upstream.res.body, {
    status: 200,
    headers: {
      "Content-Type": format === "json" ? "application/json" : "text/plain; charset=utf-8",
      // the server names it after the document and the signer
      "Content-Disposition": upstream.res.headers.get("content-disposition") ?? `attachment; filename="certificate-${id}.${format === "json" ? "json" : "txt"}"`,
      "Cache-Control": "no-store",
    },
  });
}
