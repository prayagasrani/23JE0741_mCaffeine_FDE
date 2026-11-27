"""Decide whether extracted text is real text or garbage.

Counting characters is not enough: sample_4 has hundreds of characters in its
text layer, they are just meaningless (a broken font encoding). So we look at
three signals and need all three:

1. printable ratio  - share of characters that are normal ASCII / ₹ / common
                      punctuation. Garbled layers are full of '×¸÷¿«°'.
2. word ratio       - share of tokens that look like words or numbers
                      (letters with a vowel, SKU-like codes, amounts).
3. anchor words     - a real PO mentions some of: purchase, order, total,
                      qty, vendor, amount... A Caesar-shifted or scrambled layer
                      can pass 1 and 2 but never hits these.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict

ANCHORS = {
    "purchase", "order", "po", "p.o.", "total", "qty", "quantity", "amount",
    "vendor", "supplier", "date", "description", "rate", "price", "sku", "item",
    "grand", "gstin", "invoice",
}
_OK_CHARS = re.compile(r"[A-Za-z0-9\s.,:;/\-()#&'%₹|_+@*\"–—]")
_WORDLIKE = re.compile(
    r"^(?:[A-Za-z]*[aeiouyAEIOUY][A-Za-z]*\.?,?:?|[A-Z]{1,6}-?\d+[A-Za-z0-9\-]*|[₹]?\d[\d,./\-]*[A-Za-z]{0,3}|[:#|&/\-–—_]+|[A-Z]{1,5}\.?,?)$"
)

MIN_CHARS = 40
MIN_PRINTABLE = 0.90
MIN_WORDLIKE = 0.60
MIN_ANCHORS = 2


@dataclass
class Readability:
    readable: bool
    reason: str
    chars: int
    printable_ratio: float
    wordlike_ratio: float
    anchor_hits: int

    def to_dict(self) -> dict:
        return asdict(self)


def assess(text: str | None) -> Readability:
    text = text or ""
    stripped = re.sub(r"\s+", " ", text).strip()
    n = len(stripped)
    if n < MIN_CHARS:
        return Readability(False, "almost no text (likely a scan / image-only PDF)", n, 0.0, 0.0, 0)

    printable = sum(1 for ch in stripped if _OK_CHARS.match(ch)) / n
    tokens = stripped.split(" ")
    wordlike = sum(1 for t in tokens if _WORDLIKE.match(t)) / max(len(tokens), 1)
    lowered = {t.lower().strip(":,") for t in tokens}
    anchors = len(ANCHORS & lowered)

    if printable < MIN_PRINTABLE:
        reason = f"text layer is garbled ({printable:.0%} normal characters)"
        ok = False
    elif wordlike < MIN_WORDLIKE:
        reason = f"text does not form words ({wordlike:.0%} word-like tokens)"
        ok = False
    elif anchors < MIN_ANCHORS:
        reason = "text has no purchase-order vocabulary (total, qty, vendor...)"
        ok = False
    else:
        reason = "text layer looks like a readable purchase order"
        ok = True
    return Readability(ok, reason, n, round(printable, 3), round(wordlike, 3), anchors)
