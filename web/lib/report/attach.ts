/**
 * What a person drops, pastes or picks as the source document, judged in the browser before anything is sent. One file is attached.
 * Whatever cannot be taken is refused with the way forward, and a file is never dropped silently. The server checks the type and the size again
 * (lib/report/input.ts).
 */
import { MAX_UPLOAD_BYTES, UPLOAD_TYPES } from "@/lib/report/input";

export type UploadType = (typeof UPLOAD_TYPES)[number];
export type Picked = { ok: true; file: File; type: UploadType } | { ok: false; message: string };

export const ACCEPTED_TEXT = "PDF, CSV, Excel (.xlsx), PNG or JPEG";

const [PDF, CSV, PNG, JPEG, XLSX] = UPLOAD_TYPES;

const BY_EXTENSION: Record<string, UploadType> = { pdf: PDF, csv: CSV, png: PNG, jpg: JPEG, jpeg: JPEG, jfif: JPEG, xlsx: XLSX };
/** Names a browser gives these files that are not the registered ones. Windows with Excel installed calls a CSV `application/vnd.ms-excel`. */
const ALIASES: ReadonlySet<string> = new Set(["", "application/vnd.ms-excel", "application/csv", "text/comma-separated-values", "image/pjpeg", "application/octet-stream"]);
const NAME_MAX = 120;

const extensionOf = (name: string): string => (name.includes(".") ? name.slice(name.lastIndexOf(".") + 1).toLowerCase() : "");

const megabytes = (bytes: number): string => (bytes / (1024 * 1024)).toFixed(1);

function typeOf(file: File): UploadType | undefined {
  const given = UPLOAD_TYPES.find((t) => t === file.type);
  if (given) return given;
  return ALIASES.has(file.type) ? BY_EXTENSION[extensionOf(file.name)] : undefined;
}

function refusal(file: File): string {
  const ext = extensionOf(file.name);
  if (["heic", "heif", "webp", "avif", "gif", "bmp", "tif", "tiff"].includes(ext) || /^image\//.test(file.type)) {
    return `${file.name} is a picture format that cannot be attached. Save it as JPEG or PNG first.`;
  }
  if (["zip", "rar", "7z", "gz"].includes(ext)) return `${file.name} is a compressed folder. Open it and attach the one file you need.`;
  if (ext === "xls") return `${file.name} is an old Excel file. Save it as .xlsx first.`;
  return `${file.name} cannot be attached. Attach a ${ACCEPTED_TEXT} file.`;
}

export function pickFile(files: readonly File[]): Picked {
  const [file] = files;
  if (!file) return { ok: false, message: "No file arrived. Choose the file with the button." };
  if (files.length > 1) return { ok: false, message: `One file can be attached and ${files.length} arrived. Put them in one PDF, then attach that.` };
  const type = typeOf(file);
  if (!type) return { ok: false, message: refusal(file) };
  if (file.size === 0) return { ok: false, message: `${file.name} is empty. Choose another file.` };
  if (file.size > MAX_UPLOAD_BYTES) return { ok: false, message: `That file is over 10 MB (${megabytes(file.size)} MB). Make it smaller, then attach it.` };
  if (file.name.length > NAME_MAX) return { ok: false, message: `That file name is over ${NAME_MAX} characters. Rename the file, then attach it.` };
  return { ok: true, file, type };
}

/** `3.2 of 8.0 MB sent.` */
export const sentText = (sent: number, total: number): string => `${megabytes(sent)} of ${megabytes(total)} MB sent.`;

/**
 * Send a file to its upload address and report how much has gone. XMLHttpRequest rather than fetch, because fetch cannot
 * report upload progress. Resolves to whether the store accepted it; rejects when nothing answered or `signal` stopped it.
 */
export function putFile(url: string, file: File, type: string, signal: AbortSignal, onProgress: (sent: number, total: number) => void): Promise<boolean> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const stop = () => request.abort();
    request.open("PUT", url);
    request.setRequestHeader("Content-Type", type);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded, event.total);
    };
    request.onload = () => resolve(request.status >= 200 && request.status < 300);
    request.onerror = () => reject(new Error("the upload did not arrive"));
    request.onabort = () => reject(new Error("the upload was stopped"));
    signal.addEventListener("abort", stop, { once: true });
    request.send(file);
  });
}
