"""The PO checks from section 5. Pure functions over plain data, so the same code
checks text-layer results, OCR results and hand-typed values, and is easy to test.

They run on the server when the review page is shown and again on submit, using
what is stored in the database - never trusting what the browser claims.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .extraction.normalize import paise_to_display as fmt

TOLERANCE_PAISE = 100  # ₹1


@dataclass
class Item:
    sku: str | None
    description: str | None
    quantity: int | None
    unit_price_paise: int | None
    line_total_paise: int | None


@dataclass
class Check:
    code: str
    status: str  # "pass" | "fail" | "warn"
    message: str
    fields: list[str] = field(default_factory=list)


@dataclass
class CheckReport:
    checks: list[Check]

    @property
    def blocking(self) -> list[Check]:
        return [c for c in self.checks if c.status == "fail"]

    @property
    def ok_to_submit(self) -> bool:
        return not self.blocking

    @property
    def bad_fields(self) -> set[str]:
        return {f for c in self.checks if c.status == "fail" for f in c.fields}

    def to_dict(self) -> dict:
        return {
            "ok_to_submit": self.ok_to_submit,
            "checks": [c.__dict__ for c in self.checks],
        }


def run_checks(po_number, po_date, vendor_name, total_paise, items: list[Item]) -> CheckReport:
    checks: list[Check] = []

    # 1. Required fields
    missing = [name for name, v in (
        ("po_number", po_number), ("po_date", po_date),
        ("vendor_name", vendor_name), ("total", total_paise),
    ) if v in (None, "")]
    labels = {"po_number": "PO number", "po_date": "PO date", "vendor_name": "vendor", "total": "PO total"}
    checks.append(Check("required", "fail" if missing else "pass",
                        "Missing: " + ", ".join(labels[m] for m in missing) if missing
                        else "PO number, date, vendor and total are present.", missing))

    # 2. Valid numbers
    bad = []
    if total_paise is not None and total_paise <= 0:
        bad.append("total")
    for i, it in enumerate(items):
        if it.quantity is None or it.quantity <= 0:
            bad.append(f"items.{i}.quantity")
        if it.unit_price_paise is None or it.unit_price_paise <= 0:
            bad.append(f"items.{i}.unit_price")
        if it.line_total_paise is None or it.line_total_paise < 0:
            bad.append(f"items.{i}.line_total")
    checks.append(Check("numbers", "fail" if bad else "pass",
                        f"{len(bad)} value(s) are missing, zero or negative." if bad
                        else "Quantities and prices are positive.", bad))

    if not items:
        checks.append(Check("line_math", "warn", "Line items not checked: this PO has no line items."))
        checks.append(Check("po_math", "warn", "Line items not checked: PO total can't be compared with lines."))
        return CheckReport(checks)

    # 3. Line maths: qty x unit price = line total (within ₹1)
    wrong = []
    for i, it in enumerate(items):
        if None in (it.quantity, it.unit_price_paise, it.line_total_paise):
            continue
        expected = it.quantity * it.unit_price_paise
        if abs(expected - it.line_total_paise) > TOLERANCE_PAISE:
            wrong.append((i, expected))
    if wrong:
        msg = "; ".join(f"line {i + 1}: qty × price = {fmt(exp)}, but line total says {fmt(items[i].line_total_paise)}"
                        for i, exp in wrong)
        checks.append(Check("line_math", "fail", msg, [f"items.{i}.line_total" for i, _ in wrong]))
    else:
        checks.append(Check("line_math", "pass", "Every line: quantity × unit price = line total."))

    # 4. PO maths: sum of lines = PO total (within ₹1)
    line_sum = sum(it.line_total_paise or 0 for it in items)
    if total_paise is None:
        checks.append(Check("po_math", "fail", "PO total is missing, so lines can't be compared.", ["total"]))
    elif abs(line_sum - total_paise) > TOLERANCE_PAISE:
        checks.append(Check("po_math", "fail",
                            f"Lines add up to {fmt(line_sum)}, but the PO total says {fmt(total_paise)} "
                            f"(difference {fmt(abs(line_sum - total_paise))}).", ["total"]))
    else:
        checks.append(Check("po_math", "pass", "Line totals add up to the PO total."))

    # 5. Duplicates are enforced by the UNIQUE constraint when saving (see services.py).
    return CheckReport(checks)
