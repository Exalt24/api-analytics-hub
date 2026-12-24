"""PDF samples: a fillable intake form, a filled copy, a text correction, a merged pack, two split parts and a signed copy.

Run after build_word.py, from the repository root: python office/build_pdf.py
Needs office/requirements.txt. The signing key is made at run time and thrown away, so the certificate is a test one that no viewer trusts.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path

import fitz
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import fields, signers
from pyhanko.stamp import TextStampStyle
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

OUT = Path(__file__).parent / "samples"
INK = HexColor("#1F3A5F")
SIGNATURE_BOX = (72, 150, 330, 205)
ANSWERS = {"client_name": "Sample Client", "email": "client@example.com", "service": "Brand refresh",
           "start_note": "Kick off after the deposit clears", "agreed": "/Yes"}


def make_form(path: Path) -> None:
    page = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    page.setTitle("Client intake form (sample)")
    page.setAuthor("Daniel Alexis Cruz")
    page.setFillColor(INK)
    page.setFont("Helvetica-Bold", 20)
    page.drawString(72, 720, "Client intake form")
    page.setFillColor(HexColor("#333333"))
    page.setFont("Helvetica", 10)
    page.drawString(72, 700, "Northfield Studio is a made-up business used for this sample. Fill in the fields, then sign.")
    form = page.acroForm
    for label, name, y in (("Client name", "client_name", 650), ("Email", "email", 605), ("Start note", "start_note", 515)):
        page.drawString(72, y + 6, label)
        form.textfield(name=name, x=200, y=y, width=300, height=22, borderColor=INK, tooltip=label)
    page.drawString(72, 566, "Service")
    form.choice(name="service", x=200, y=560, width=300, height=22, borderColor=INK, value="Brand refresh",
                options=["Brand refresh", "Website", "Print pack"], tooltip="Service")
    form.checkbox(name="agreed", x=72, y=460, size=16, borderColor=INK, tooltip="Agrees to the terms")
    page.drawString(96, 464, "I agree to the service terms sent with this form.")
    page.drawString(72, 215, "Signature")
    page.drawString(72, 120, "Payment is due within 14 days of the invoice date.")
    page.save()


def fill(source: Path, target: Path) -> None:
    writer = PdfWriter()
    writer.append(PdfReader(source))
    writer.update_page_form_field_values(writer.pages[0], ANSWERS, auto_regenerate=False)
    writer.set_need_appearances_writer(True)
    with target.open("wb") as handle:
        writer.write(handle)


def correct_text(source: Path, target: Path, old: str, new: str) -> None:
    """Removes the old line from the page content (not just covers it) and writes the new one in its place."""
    document = fitz.open(source)
    page = document[0]
    hit = page.search_for(old)[0]
    page.add_redact_annot(hit, fill=(1, 1, 1))
    page.apply_redactions()
    page.insert_text((hit.x0, hit.y1 - 2.5), new, fontname="helv", fontsize=10, color=(0.2, 0.2, 0.2))
    document.save(target, garbage=3, deflate=True)


def merge(parts: list[tuple[str, Path]], target: Path) -> None:
    writer = PdfWriter()
    for title, path in parts:
        writer.append(str(path), outline_item=title, import_outline=False)
    with target.open("wb") as handle:
        writer.write(handle)


def split(source: Path, ranges: list[tuple[str, int, int]]) -> None:
    for name, first, last in ranges:
        writer = PdfWriter()
        writer.append(str(source), pages=(first, last), import_outline=False)
        with (OUT / name).open("wb") as handle:
            writer.write(handle)


def test_signer(folder: Path) -> signers.SimpleSigner:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Sample Signer (test certificate)")])
    now = dt.datetime.now(dt.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
                   .not_valid_after(now + dt.timedelta(days=365))
                   .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), critical=True)
                   .sign(key, hashes.SHA256()))
    key_file, cert_file = folder / "key.pem", folder / "cert.pem"
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return signers.SimpleSigner.load(str(key_file), str(cert_file))


def sign(source: Path, target: Path) -> None:
    with tempfile.TemporaryDirectory() as folder, source.open("rb") as handle, target.open("wb") as out:
        writer = IncrementalPdfFileWriter(handle, strict=False)
        fields.append_signature_field(writer, fields.SigFieldSpec("client_signature", box=SIGNATURE_BOX, on_page=0))
        meta = signers.PdfSignatureMetadata(field_name="client_signature", reason="Sample signature for a demonstration")
        style = TextStampStyle(stamp_text="Signed by %(signer)s\n%(ts)s", background=None, border_width=1)
        signers.PdfSigner(meta, signer=test_signer(Path(folder)), stamp_style=style).sign_pdf(writer, output=out)


def main() -> None:
    form = OUT / "intake-form.pdf"
    make_form(form)
    fill(form, OUT / "intake-form-filled.pdf")
    correct_text(form, OUT / "intake-form-corrected.pdf", "Payment is due within 14 days of the invoice date.",
                 "Payment is due within 7 days of the invoice date.")
    handbook = OUT / "office-handbook.pdf"
    pages = len(PdfReader(handbook).pages)
    merge([("Office handbook", handbook), ("Intake form", form)], OUT / "client-pack.pdf")
    split(OUT / "client-pack.pdf", [("client-pack-part-1-handbook.pdf", 0, pages), ("client-pack-part-2-form.pdf", pages, pages + 1)])
    sign(OUT / "intake-form-filled.pdf", OUT / "intake-form-signed.pdf")
    print("wrote the form, filled, corrected, merged, split and signed PDFs")


if __name__ == "__main__":
    main()
