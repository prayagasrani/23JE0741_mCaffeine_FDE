"""PDF -> extraction result. Text layer first; OCR only when the text is unusable.

Decision flow
-------------
  read text layer (pdfplumber)
      |
  readability.assess(text) -- readable --> parse -> method "text_layer"
      | not readable
  OCR enabled and Tesseract installed?
      | yes                                   | no
  render pages (pypdfium2, 300 dpi)           method "none": tell the user it
  -> Tesseract -> assess -> parse             can't be read; empty form for
  -> method "ocr" (with a 'verify' warning)   manual entry. Never fill garbage.
"""
from __future__ import annotations

import io
import os
import logging
import shutil
from dataclasses import dataclass, field

import pdfplumber

from .layout import Word, build_lines
from .parser import ParsedPO, parse_lines
from .readability import Readability, assess

log = logging.getLogger("po.extraction")

MAX_PAGES = 5
OCR_DPI = 300
OCR_LOW_CONFIDENCE = 70


@dataclass
class ExtractionResult:
    method: str  # "text_layer" | "ocr" | "none"
    readable: bool
    message: str
    readability: dict
    parsed: ParsedPO | None
    warnings: list[str] = field(default_factory=list)
    ocr_mean_confidence: float | None = None


class PdfError(Exception):
    """The upload is not a PDF we can open at all (corrupt, encrypted...)."""


def _text_layer_words(data: bytes) -> tuple[str, list[list[Word]]]:
    pages_words: list[list[Word]] = []
    texts: list[str] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages[:MAX_PAGES]:
                texts.append(page.extract_text() or "")
                pages_words.append([
                    Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"])
                    for w in page.extract_words()
                ])
    except Exception as exc:  # pdfminer raises many different types
        raise PdfError(f"could not open PDF: {exc.__class__.__name__}") from exc
    return "\n".join(texts), pages_words


# One Tesseract thread. On a small shared CPU (Render free tier) extra threads only
# fight each other; locally one thread was also faster (1.1 s vs 1.6 s for sample 4).
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def _ocr_words(data: bytes) -> tuple[str, list[list[Word]], float | None]:
    import pypdfium2 as pdfium
    import pytesseract
    from pytesseract import Output

    pdf = pdfium.PdfDocument(data)
    pages_words: list[list[Word]] = []
    texts: list[str] = []
    confs: list[float] = []
    try:
        for i in range(min(len(pdf), MAX_PAGES)):
            page = pdf[i]
            bitmap = page.render(scale=OCR_DPI / 72)  # 300 dpi: at 200 dpi a whole line item went missing
            image = bitmap.to_pil().convert("L")
            bitmap.close()  # free the full-colour page bitmap before Tesseract runs
            page.close()
            d = pytesseract.image_to_data(image, config="--psm 3", output_type=Output.DICT)
            del image
            words: list[Word] = []
            for j, text in enumerate(d["text"]):
                text = (text or "").strip()
                conf = float(d["conf"][j])
                if not text or conf < 0:
                    continue
                words.append(Word(text, d["left"][j], d["left"][j] + d["width"][j],
                                  d["top"][j], d["top"][j] + d["height"][j], conf))
                confs.append(conf)
            pages_words.append(words)
            texts.append(" ".join(w.text for w in words))
    finally:
        pdf.close()
    mean_conf = round(sum(confs) / len(confs), 1) if confs else None
    return "\n".join(texts), pages_words, mean_conf


def _parse_pages(pages_words: list[list[Word]]) -> ParsedPO:
    lines = []
    for words in pages_words:
        lines.extend(build_lines(words))
    return parse_lines(lines)


def extract(data: bytes, ocr_enabled: bool = True) -> ExtractionResult:
    text, pages_words = _text_layer_words(data)
    r: Readability = assess(text)
    if r.readable:
        parsed = _parse_pages(pages_words)
        return ExtractionResult("text_layer", True, "Read from the PDF's text layer.",
                                r.to_dict(), parsed, list(parsed.notes))

    log.info("text layer unusable: %s", r.reason)
    unreadable_msg = (
        f"This PDF can't be read automatically ({r.reason}). "
        "Please type the details from the PDF into the form."
    )
    if not (ocr_enabled and ocr_available()):
        return ExtractionResult("none", False, unreadable_msg, r.to_dict(), None)

    try:
        ocr_text, ocr_pages, mean_conf = _ocr_words(data)
    except Exception:
        log.exception("OCR failed")
        return ExtractionResult("none", False, unreadable_msg, r.to_dict(), None)

    r_ocr = assess(ocr_text)
    if not r_ocr.readable:
        return ExtractionResult("none", False,
                                f"This PDF can't be read automatically, even with OCR ({r_ocr.reason}). "
                                "Please type the details into the form.",
                                r_ocr.to_dict(), None, ocr_mean_confidence=mean_conf)

    parsed = _parse_pages(ocr_pages)
    warnings = [
        "Read with OCR because the PDF had no usable text layer. "
        "OCR can confuse 0/O, 1/l, 5/S and drop digits - check every value against the PDF."
    ] + list(parsed.notes)
    low = sorted({w.text for page in ocr_pages for w in page
                  if w.conf is not None and w.conf < OCR_LOW_CONFIDENCE and any(c.isdigit() for c in w.text)})
    if low:
        warnings.append("OCR was unsure about: " + ", ".join(low[:10]))
    return ExtractionResult("ocr", True, "Read with OCR (text layer was unusable).",
                            r_ocr.to_dict(), parsed, warnings, mean_conf)


def result_to_dict(res: ExtractionResult) -> dict:
    """Shape matching the brief's example output (money as exact decimal strings)."""
    from .normalize import paise_to_plain

    p = res.parsed
    items = []
    calc = 0
    if p:
        for it in p.items:
            items.append({
                "sku": it.sku,
                "description": it.description,
                "quantity": it.quantity,
                "unit_price": paise_to_plain(it.unit_price_paise),
                "line_total": paise_to_plain(it.line_total_paise),
            })
            calc += it.line_total_paise or 0
    doc_total = p.total_paise if p else None
    return {
        "po_number": p.po_number if p else None,
        "po_date": p.po_date_iso if p else None,
        "vendor_name": p.vendor_name if p else None,
        "line_items": items,
        "document_total": paise_to_plain(doc_total) if doc_total is not None else None,
        "calculated_total": paise_to_plain(calc) if items else None,
        "totals_match": (abs(calc - doc_total) <= 100) if (items and doc_total is not None) else None,
        "extraction_method": res.method,
        "readable": res.readable,
        "message": res.message,
        "warnings": res.warnings,
        "readability": res.readability,
        "ocr_mean_confidence": res.ocr_mean_confidence,
    }
