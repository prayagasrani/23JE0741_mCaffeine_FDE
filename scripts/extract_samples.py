"""Run the extractor + checks on PDFs and write one JSON file per PDF.

    python scripts/extract_samples.py samples/*.pdf --out outputs
    python scripts/extract_samples.py samples/sample_4_garbled.pdf --no-ocr
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.checks import Item, run_checks  # noqa: E402
from app.extraction.normalize import parse_date  # noqa: E402
from app.extraction.pdf import extract, result_to_dict  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args()
    seen: set[str] = set()
    for path in args.pdfs:
        res = extract(Path(path).read_bytes(), ocr_enabled=not args.no_ocr)
        out = result_to_dict(res)
        p = res.parsed
        if p:
            report = run_checks(p.po_number, parse_date(p.po_date_iso), p.vendor_name, p.total_paise,
                                [Item(i.sku, i.description, i.quantity, i.unit_price_paise, i.line_total_paise)
                                 for i in p.items])
            out["checks"] = report.to_dict()
        # Duplicate check, the way the database's UNIQUE constraint would apply it in upload order.
        out["duplicate_of_earlier_upload"] = bool(p and p.po_number and p.po_number in seen)
        if p and p.po_number:
            seen.add(p.po_number)
        text = json.dumps(out, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).mkdir(parents=True, exist_ok=True)
            target = Path(args.out) / (Path(path).stem + ".json")
            target.write_text(text + "\n", encoding="utf-8")
            print(f"{path} -> {target}")
        else:
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
