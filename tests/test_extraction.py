import shutil

import pytest

from app.checks import Item, run_checks
from app.extraction.normalize import paise_to_display, parse_date, parse_money_to_paise
from app.extraction.pdf import extract, result_to_dict
from app.extraction.readability import assess
from conftest import sample_bytes


@pytest.mark.parametrize("text", ["₹1,24,500.00", "Rs. 124500", "INR 1,24,500", "124,500", "Rs.1,24,500/-"])
def test_money_formats_parse_to_same_value(text):
    assert parse_money_to_paise(text) == 12_450_000


@pytest.mark.parametrize("text", ["", "abc", "12.3.4", None])
def test_bad_money_is_none_not_a_guess(text):
    assert parse_money_to_paise(text) is None


@pytest.mark.parametrize("text", ["15-11-2026", "15/11/2026", "15.11.2026", "15 Nov 2026", "2026-11-15"])
def test_dates_are_day_first(text):
    assert parse_date(text).isoformat() == "2026-11-15"


def test_impossible_date_rejected():
    assert parse_date("31-02-2026") is None


def test_indian_grouping():
    assert paise_to_display(25_420_000) == "₹2,54,200.00"


def test_garbled_text_is_unreadable_but_real_text_is_readable():
    assert not assess("×¸÷ ¿«°×¦¶ U«¿¦®¸÷¿°§¯ ×C±¿§¨°¤¤¦ ¶÷¯°·¨¨¸ «¬¬Y¶ ·A÷¤¶T¨© ¯±¶§®").readable
    # Plenty of normal letters, but no PO vocabulary (Caesar-shifted text).
    assert not assess("Qvsdibtf Psefs ovncfs jt ifsf boe uif upubm jt ifsf gps uif wfoeps").readable
    assert assess("PURCHASE ORDER PO Number : PO-2026-001 Vendor : ABC Industries PO TOTAL : 1,24,500.00").readable


def test_sample1_digital_full_extraction():
    out = result_to_dict(extract(sample_bytes("sample_1_digital.pdf"), ocr_enabled=False))
    assert out["extraction_method"] == "text_layer"
    assert (out["po_number"], out["po_date"], out["vendor_name"]) == ("PO-2026-001", "2026-11-15", "ABC Industries")
    assert [i["sku"] for i in out["line_items"]] == ["MC-001", "MC-014", "HY-203", "MC-027", "HY-118"]
    # wrapped description is joined back together
    assert out["line_items"][3]["description"] == "Coffee Body Scrub with Arabica Extract and Walnut Shell 250g"
    assert out["line_items"][4]["unit_price"] == "245.50"
    assert out["document_total"] == out["calculated_total"] == "254200.00"
    assert out["totals_match"] is True


def test_sample2_mismatch_is_flagged():
    out = result_to_dict(extract(sample_bytes("sample_2_mismatch.pdf"), ocr_enabled=False))
    assert out["po_number"] == "PO-2026-003"  # 'P.O. #' label
    assert out["po_date"] == "2026-11-20"     # dotted date
    assert out["document_total"] == "142500.00"
    assert out["calculated_total"] == "124500.00"
    assert out["totals_match"] is False


def test_sample3_same_number_different_date_format():
    out = result_to_dict(extract(sample_bytes("sample_3_resent.pdf"), ocr_enabled=False))
    assert out["po_number"] == "PO-2026-001"
    assert out["po_date"] == "2026-11-15"     # '15 Nov 2026'


def test_sample4_garbled_not_filled_with_garbage():
    out = result_to_dict(extract(sample_bytes("sample_4_garbled.pdf"), ocr_enabled=False))
    assert out["extraction_method"] == "none"
    assert out["readable"] is False
    assert out["po_number"] is None and out["line_items"] == []
    assert "can't be read automatically" in out["message"]


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract not installed")
def test_sample4_ocr_reads_other_template():
    out = result_to_dict(extract(sample_bytes("sample_4_garbled.pdf"), ocr_enabled=True))
    assert out["extraction_method"] == "ocr"
    assert (out["po_number"], out["po_date"], out["vendor_name"]) == ("PO-2026-005", "2026-11-22", "Green Leaf Naturals")
    assert len(out["line_items"]) == 4
    assert out["document_total"] == out["calculated_total"] == "191400.00"


def _item(q, p, t):
    return Item("X-1", "thing", q, p, t)


def test_checks_catch_line_and_po_maths():
    r = run_checks("PO-1", "2026-11-15", "V", 14_250_000,
                   [_item(500, 12_000, 6_000_000), _item(300, 9_500, 2_850_000), _item(200, 18_000, 3_600_000)])
    codes = {c.code: c.status for c in r.checks}
    assert codes["line_math"] == "pass" and codes["po_math"] == "fail"
    assert "total" in r.bad_fields and not r.ok_to_submit

    r = run_checks("PO-1", "2026-11-15", "V", 1_200_000, [_item(500, 12_000, 1_200_000)])  # 1,20,000 typed as 12,000
    assert {c.code: c.status for c in r.checks}["line_math"] == "fail"
    assert "items.0.line_total" in r.bad_fields


def test_rupee_tolerance():
    r = run_checks("PO-1", "2026-11-15", "V", 100_050, [_item(3, 33_333, 100_000)])  # off by 99 paise
    assert r.ok_to_submit


def test_no_line_items_is_a_visible_warning_not_a_silent_pass():
    r = run_checks("PO-1", "2026-11-15", "V", 100, [])
    assert any(c.status == "warn" and "Line items not checked" in c.message for c in r.checks)


def test_required_and_positive_numbers():
    r = run_checks(None, None, "", None, [_item(0, -5, 0)])
    assert {"po_number", "po_date", "vendor_name", "total", "items.0.quantity", "items.0.unit_price"} <= r.bad_fields
