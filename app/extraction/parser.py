"""Turn the lines of a PO page into header fields, line items and a total.

Deliberately rule-based (regex + layout), not an LLM: every value can be traced
to a line on the page, it runs offline (supplier documents never leave our
servers), and it can't invent a plausible-looking number.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .layout import Line, Segment, segment_below
from .normalize import parse_date, parse_money_to_paise, parse_quantity

MONEY = r"(?:₹|INR|Rs\.?)?\s*\d[\d,]*(?:\.\d{1,2})?"
DATE = r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}"

PO_LABEL = r"(?:P\.?\s?O\.?\s*(?:Number|No\.?|#)|Purchase\s+Order\s*(?:Number|No\.?|#)|Order\s*(?:Number|No\.?|#))"
PO_VALUE = r"[A-Z0-9][A-Z0-9\-/]*\d[A-Z0-9\-/]*"
DATE_LABEL = r"(?:P\.?\s?O\.?\s*Date|Order\s+Date|Date)"
VENDOR_LABEL = r"(?:Vendor|Supplier)(?:\s+Name)?"
TOTAL_LABEL = r"(?:P\.?\s?O\.?\s*TOTAL|GRAND\s+TOTAL|TOTAL\s+AMOUNT|NET\s+TOTAL|TOTAL)"

ITEM_RE = re.compile(
    rf"^(?:\d{{1,3}}\s+)?"                      # optional 'Sr.' number
    rf"(?P<sku>[A-Z]{{1,6}}-?\d{{1,6}}[A-Z]?)\s+"  # SKU like MC-001 / HY305
    rf"(?P<desc>.+?)\s+"
    rf"(?P<qty>\d[\d,]*)\s+"
    rf"(?P<price>{MONEY})\s+"
    rf"(?P<amount>{MONEY})$"
)
TABLE_HEADER_RE = re.compile(r"\b(description|item)\b.*\bqty|\bsku\b.*\bqty", re.I)
TABLE_END_RE = re.compile(rf"{TOTAL_LABEL}|amount in words|^terms|^notes|authori[sz]ed", re.I)
HAS_MONEY_RE = re.compile(r"\d[\d,]*\.\d{2}\b")


@dataclass
class ParsedItem:
    sku: str
    description: str
    quantity: int | None
    unit_price_paise: int | None
    line_total_paise: int | None
    source_line: str


@dataclass
class ParsedPO:
    po_number: str | None = None
    po_date_iso: str | None = None
    po_date_raw: str | None = None
    vendor_name: str | None = None
    total_paise: int | None = None
    total_raw: str | None = None
    items: list[ParsedItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    # OCR draws table borders as '|' and sometimes uses en-dashes in codes.
    return re.sub(r"\s+", " ", text.replace("|", " ")).strip()


def _search_segments(lines: list[Line], label: str, value: str):
    """Find 'Label : value' inside one segment, else label alone with value below."""
    inline = re.compile(rf"{label}\s*[:#\-]?\s*:?\s*(?P<v>{value})", re.I)
    alone = re.compile(rf"^{label}\s*[:#]?$", re.I)
    for i, line in enumerate(lines):
        for seg in line.segments:
            t = _clean(seg.text)
            m = inline.search(t)
            if m:
                return m.group("v").strip(), "inline"
    for i, line in enumerate(lines):
        for seg in line.segments:
            if alone.match(_clean(seg.text)):
                below = segment_below(lines, i, seg)
                if below:
                    m = re.match(rf"(?P<v>{value})", _clean(below.text), re.I)
                    if m:
                        return m.group("v").strip(), "below"
    return None, None


def _find_vendor(lines: list[Line]) -> str | None:
    inline = re.compile(rf"^{VENDOR_LABEL}\s*:\s*(?P<v>.+)$", re.I)
    alone = re.compile(rf"^{VENDOR_LABEL}\s*:?$", re.I)
    for i, line in enumerate(lines):
        for seg in line.segments:
            t = _clean(seg.text)
            m = inline.match(t)
            if m:
                return _strip_trailing_labels(m.group("v"))
            if alone.match(t):
                below = segment_below(lines, i, seg)
                if below:
                    return _strip_trailing_labels(_clean(below.text))
    return None


def _strip_trailing_labels(v: str) -> str:
    # Safety net in case two columns were not separated by a big enough gap.
    v = re.split(r"\s+(?:Delivery|Deliver\s+To|Ship\s+To|Payment|GSTIN|P\.?O\.?\s*Date|Date)\b", v, flags=re.I)[0]
    return v.strip(" :,-")


def _find_total(lines: list[Line]) -> tuple[int | None, str | None]:
    # Prefer explicit grand/PO totals over a bare "Total".
    for pattern in (r"(?:P\.?\s?O\.?\s*TOTAL|GRAND\s+TOTAL|TOTAL\s+AMOUNT|NET\s+TOTAL)", r"\bTOTAL"):
        rx = re.compile(rf"{pattern}\s*:?\s*(?P<v>{MONEY})", re.I)
        for line in reversed(lines):  # totals live at the bottom
            t = _clean(line.text)
            if re.search(r"sub\s*-?\s*total", t, re.I):
                continue
            m = rx.search(t)
            if m:
                return parse_money_to_paise(m.group("v")), m.group("v").strip()
    return None, None


def _find_items(lines: list[Line]) -> tuple[list[ParsedItem], list[str]]:
    items: list[ParsedItem] = []
    notes: list[str] = []
    in_table = False
    for line in lines:
        t = _clean(line.text)
        if not in_table:
            if TABLE_HEADER_RE.search(t):
                in_table = True
            elif ITEM_RE.match(t):  # table without a recognisable header row
                in_table = True
            else:
                continue
            if TABLE_HEADER_RE.search(t):
                continue
        if TABLE_END_RE.search(t):
            break
        m = ITEM_RE.match(t)
        if m:
            items.append(ParsedItem(
                sku=m["sku"],
                description=m["desc"].strip(),
                quantity=parse_quantity(m["qty"]),
                unit_price_paise=parse_money_to_paise(m["price"]),
                line_total_paise=parse_money_to_paise(m["amount"]),
                source_line=t,
            ))
        elif items and not HAS_MONEY_RE.search(t):
            # A description that wrapped onto a second line.
            items[-1].description += " " + t
            items[-1].source_line += " / " + t
        elif t:
            notes.append(f"Could not read table row: '{t[:80]}'")
    return items, notes


def parse_lines(lines: list[Line]) -> ParsedPO:
    po = ParsedPO()

    num, _ = _search_segments(lines, PO_LABEL, PO_VALUE)
    if not num:  # last resort: anything shaped like PO-2026-001
        for line in lines:
            m = re.search(r"\bP\.?O[-/ ]?\d{2,4}[-/]\d{1,6}\b", line.text, re.I)
            if m:
                num = m.group(0)
                po.notes.append("PO number found without a label; please confirm it.")
                break
    po.po_number = num.upper().replace(" ", "") if num else None

    raw_date, _ = _search_segments(lines, DATE_LABEL, DATE)
    po.po_date_raw = raw_date
    d = parse_date(raw_date)
    po.po_date_iso = d.isoformat() if d else None
    if raw_date and not d:
        po.notes.append(f"Date '{raw_date}' could not be understood.")

    po.vendor_name = _find_vendor(lines)
    po.total_paise, po.total_raw = _find_total(lines)
    po.items, item_notes = _find_items(lines)
    po.notes.extend(item_notes)
    return po
