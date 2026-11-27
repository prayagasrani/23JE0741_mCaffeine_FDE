"""Parsing of money, quantities and dates as they appear on Indian POs.

Money is always handled as integer paise (1 rupee = 100 paise). Floats are never
used, so 245.50 * 400 can't turn into 98199.99999.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# Currency markers we strip before reading the number.
_CURRENCY_RE = re.compile(r"(₹|\bINR\b|\bRs\.?|\bRupees\b)", re.IGNORECASE)

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_money_to_paise(value: str | None) -> int | None:
    """'₹1,24,500.00', 'Rs. 124500', 'INR 1,24,500', '124,500' -> 12450000.

    Returns None when the text is not a plain amount (so we never guess).
    """
    if value is None:
        return None
    text = _CURRENCY_RE.sub("", str(value))
    text = text.replace(",", "").replace(" ", "").replace(" ", "").strip()
    text = text.rstrip("/-")  # "Rs. 500/-" is a common Indian way to write amounts
    if not text or not re.fullmatch(r"-?\d+(\.\d+)?", text):
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_quantity(value: str | None) -> int | None:
    """'1,200' -> 1200. Quantities are whole units; '12.5' is rejected."""
    if value is None:
        return None
    text = str(value).replace(",", "").replace(" ", "").strip()
    if not re.fullmatch(r"-?\d+", text):
        return None
    return int(text)


def parse_date(value: str | None) -> date | None:
    """Day-first dates: 15-11-2026, 15/11/2026, 15.11.2026, 15 Nov 2026.

    ISO 2026-11-15 (what our own form sends back) is also accepted.
    Returns None for anything ambiguous or impossible (31-02-2026).
    """
    if not value:
        return None
    text = str(value).strip()
    try:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", text)
        if m:
            year = int(m[3])
            if year < 100:
                year += 2000
            return date(year, int(m[2]), int(m[1]))
        m = re.fullmatch(r"(\d{1,2})[\s\-]+([A-Za-z]{3,9})[\s\-,]+(\d{4})", text)
        if m:
            month = MONTHS.get(m[2][:4].lower()) or MONTHS.get(m[2][:3].lower())
            if month:
                return date(int(m[3]), month, int(m[1]))
    except ValueError:
        return None
    return None


def paise_to_display(paise: int | None) -> str:
    """12450000 -> '₹1,24,500.00' (Indian digit grouping)."""
    if paise is None:
        return ""
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    rupees, rem = divmod(paise, 100)
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}₹{s}.{rem:02d}"


def paise_to_plain(paise: int | None) -> str:
    """12450000 -> '124500.00' (for editable form inputs)."""
    if paise is None:
        return ""
    sign = "-" if paise < 0 else ""
    rupees, rem = divmod(abs(paise), 100)
    return f"{sign}{rupees}.{rem:02d}"


def date_to_display(d: date | None) -> str:
    return d.strftime("%d-%m-%Y") if d else ""
