# Office document samples

Word, PDF and Excel files built by script, with made-up content, and read back by [`tests/test_office_samples.py`](../tests/test_office_samples.py).

| File | What it shows |
|---|---|
| [office-handbook.docx](samples/office-handbook.docx) ([PDF render](samples/office-handbook.pdf)) | Heading and custom styles, a table of contents with page numbers and links, three tables with repeating header rows, tracked insertions and deletions |
| [office-template.dotx](samples/office-template.dotx) | The same styles as a Word template |
| [intake-form.pdf](samples/intake-form.pdf), [filled](samples/intake-form-filled.pdf), [signed](samples/intake-form-signed.pdf) | Fillable fields (text, list, checkbox), then a digital signature |
| [intake-form-corrected.pdf](samples/intake-form-corrected.pdf) | A line of text in an existing PDF replaced |
| [client-pack.pdf](samples/client-pack.pdf), [part 1](samples/client-pack-part-1-handbook.pdf), [part 2](samples/client-pack-part-2-form.pdf) | Two files merged into one, then split again |
| [pricing-model.xlsx](samples/pricing-model.xlsx) | XLOOKUP (exact and volume tier), a margin calculator, SUMIFS and COUNTIFS, conditional formats and a PivotTable |

## Rebuild

LibreOffice 24.8 or newer is needed for the contents page numbers, XLOOKUP values and the PivotTable.

```bash
pip install -r office/requirements.txt
python office/build_word.py
python office/build_pdf.py
python office/build_excel.py
```

## Limits

The files have been opened and rendered in LibreOffice and read back with Python libraries, not opened in Microsoft Word or Excel. The signature uses a test certificate made at build time, so a PDF viewer reports the signer as untrusted.
