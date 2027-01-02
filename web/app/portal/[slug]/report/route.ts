import { refusalPage } from "@/lib/portal";
import { runExport } from "@/lib/report/export";
import { FORMATS, MONTH, type Format } from "@/lib/report/input";
import { getDb } from "@/lib/server/db";
import { portalKey } from "@/lib/server/portal-key";

/**
 * The client's own report for one month, as the PDF, CSV or Excel file the agency would export: the same code builds it, with no written summary.
 * Read with the portal key, so a client can only ever be given their own account's figures.
 */
export async function GET(request: Request, { params }: { params: Promise<{ slug: string }> }): Promise<Response> {
  const { slug } = await params;
  const query = new URL(request.url).searchParams;
  const month = query.get("month") ?? "";
  const format = query.get("format") as Format;
  if (!MONTH.test(month) || !FORMATS.includes(format)) return new Response(null, { status: 404 });

  const again = `/report?month=${month}&amp;format=${format}`;
  const { key, access } = await portalKey(slug);
  if (!access.ok) {
    if (access.status !== 503) return refusalPage(401, "Sign in with your viewer key first.", "/");
    return refusalPage(503, "The key could not be checked just now.", again);
  }
  const file = await runExport({ db: await getDb(), model: null }, { apiKey: key, month, format, includeSummary: false });
  if (!file.ok) {
    if (file.code === "no_data" || (file.code === "invalid_input" && file.fieldErrors?.month)) return refusalPage(404, "No figures are stored for that month.", again);
    // the key's own limit: trying again would not change the answer, so the way on is back to the portal
    if (file.code === "forbidden") return refusalPage(403, file.message, "/");
    return refusalPage(503, "The report could not be made just now.", again);
  }
  return new Response(new Uint8Array(file.bytes), {
    status: 200,
    headers: { "Content-Type": file.mimeType, "Content-Disposition": `attachment; filename="${file.filename}"`, "Cache-Control": "no-store" },
  });
}
