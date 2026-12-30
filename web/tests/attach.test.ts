/**
 * What may be attached to a report, judged in the browser: one file, of a type the server takes, and a refusal that says what to do
 * instead for the shapes people actually try (a phone picture, a zip, an old spreadsheet, several files at once).
 */
import { describe, expect, it } from "vitest";
import { pickFile, sentText } from "@/lib/report/attach";
import { MAX_UPLOAD_BYTES } from "@/lib/report/input";

const file = (name: string, type: string, body: string | Uint8Array = "a,b") => new File([body as BlobPart], name, { type });
const refused = (files: File[]): string => {
  const picked = pickFile(files);
  return picked.ok ? "" : picked.message;
};

describe("pickFile", () => {
  it("takes the five kinds by the type the browser gives", () => {
    for (const [name, type] of [
      ["a.pdf", "application/pdf"],
      ["a.csv", "text/csv"],
      ["a.png", "image/png"],
      ["a.jpg", "image/jpeg"],
      ["a.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
    ] as const) {
      expect(pickFile([file(name, type)])).toMatchObject({ ok: true, type });
    }
  });

  it("goes by the file extension when the browser names the type differently or not at all", () => {
    expect(pickFile([file("statement.csv", "application/vnd.ms-excel")])).toMatchObject({ ok: true, type: "text/csv" });
    expect(pickFile([file("statement.CSV", "")])).toMatchObject({ ok: true, type: "text/csv" });
    expect(pickFile([file("photo.jfif", "")])).toMatchObject({ ok: true, type: "image/jpeg" });
  });

  it("does not let an extension override a type that says it is something else", () => {
    expect(pickFile([file("notes.pdf", "text/html")]).ok).toBe(false);
  });

  it("says the way forward for a shape it cannot take", () => {
    expect(refused([file("p.heic", "image/heic")])).toBe("p.heic is a picture format that cannot be attached. Save it as JPEG or PNG first.");
    expect(refused([file("p.webp", "image/webp")])).toContain("Save it as JPEG or PNG first.");
    expect(refused([file("all.zip", "application/zip")])).toBe("all.zip is a compressed folder. Open it and attach the one file you need.");
    expect(refused([file("old.xls", "application/vnd.ms-excel")])).toBe("old.xls is an old Excel file. Save it as .xlsx first.");
    expect(refused([file("run.exe", "application/x-msdownload")])).toBe("run.exe cannot be attached. Attach a PDF, CSV, Excel (.xlsx), PNG or JPEG file.");
  });

  it("refuses several files, none, an empty one, one over 10 MB and a name over 120 characters", () => {
    expect(refused([file("a.csv", "text/csv"), file("b.csv", "text/csv")])).toContain("One file can be attached and 2 arrived.");
    expect(refused([])).toBe("No file arrived. Choose the file with the button.");
    expect(refused([file("a.csv", "text/csv", "")])).toBe("a.csv is empty. Choose another file.");
    expect(refused([file("big.pdf", "application/pdf", new Uint8Array(MAX_UPLOAD_BYTES + 1))])).toContain("That file is over 10 MB");
    expect(refused([file(`${"n".repeat(120)}.csv`, "text/csv")])).toContain("over 120 characters");
    expect(pickFile([file("big.pdf", "application/pdf", new Uint8Array(MAX_UPLOAD_BYTES))]).ok).toBe(true);
  });

  it("writes how much has gone in megabytes", () => {
    expect(sentText(3 * 1024 * 1024, 8 * 1024 * 1024)).toBe("3.0 of 8.0 MB sent.");
  });
});
