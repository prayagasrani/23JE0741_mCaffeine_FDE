"""Section 3 rules, exercised through the JSON API exactly as curl/Postman would."""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from conftest import sample_bytes


def upload(client, name):
    return client.post("/api/pos", files={"file": (name, sample_bytes(name), "application/pdf")})


@pytest.fixture(scope="module")
def po1(login):
    r = upload(login("creator1"), "sample_1_digital.pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["po"]["status"] == "DRAFT"
    assert body["po"]["extraction_method"] == "text_layer"
    assert body["po"]["checks"]["ok_to_submit"] is True
    return body["po"]["id"]


def test_health(anon):
    r = anon.get("/health")
    assert r.status_code == 200 and r.json()["database"] == "ok"


@pytest.mark.parametrize("method,path", [
    ("get", "/api/pos"), ("get", "/api/pos/1"), ("post", "/api/pos/1/submit"),
    ("post", "/api/pos/1/approve"), ("post", "/api/pos/1/reject"), ("get", "/api/pos/1/pdf"),
])
def test_rule1_no_login_is_401(anon, method, path):
    assert getattr(anon, method)(path).status_code == 401


def test_wrong_password_is_401(anon):
    assert anon.post("/api/login", json={"username": "creator1", "password": "nope"}).status_code == 401


def test_html_pages_redirect_to_login(anon):
    r = anon.get("/pos", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_rule4_other_creator_gets_404(login, po1):
    c2 = login("creator2")
    assert c2.get(f"/api/pos/{po1}").status_code == 404
    assert c2.put(f"/api/pos/{po1}", json={"po_number": "HACK"}).status_code == 404
    assert c2.post(f"/api/pos/{po1}/submit").status_code == 404
    assert c2.get(f"/api/pos/{po1}/pdf").status_code == 404
    assert all(p["id"] != po1 for p in c2.get("/api/pos").json()["mine"])


def test_drafts_are_private_even_from_approvers(login, po1):
    assert login("approver1").get(f"/api/pos/{po1}").status_code == 404


def test_duplicate_blocked_without_leaking_owner(login, po1):
    r = upload(login("creator2"), "sample_3_resent.pdf")
    assert r.status_code == 409
    msg = r.json()["error"]
    assert "PO-2026-001 already exists" in msg
    assert "creator1" not in msg and "ABC" not in msg


def test_duplicate_blocked_on_edit_too(login, po1):
    c2 = login("creator2")
    r = upload(c2, "sample_4_garbled.pdf")  # unreadable (OCR off in tests) -> empty draft
    assert r.status_code == 201
    po = r.json()["po"]
    assert po["extraction_method"] == "none" and po["po_number"] is None and po["line_items"] == []
    r = c2.put(f"/api/pos/{po['id']}", json={"po_number": "po-2026-001", "po_date": "22/11/2026",
                                             "vendor_name": "Green Leaf Naturals", "total": "Rs. 1,91,400.00"})
    assert r.status_code == 409


def test_creator_cannot_approve(login, po1):
    c1 = login("creator1")
    assert c1.post(f"/api/pos/{po1}/submit").json()["status"] == "SUBMITTED"
    assert c1.post(f"/api/pos/{po1}/approve").status_code == 403          # rule 2
    assert c1.put(f"/api/pos/{po1}", json={"vendor_name": "x"}).status_code == 409  # locked once submitted
    assert c1.post(f"/api/pos/{po1}/submit").status_code == 409


def test_approver_cannot_edit_contents(login, po1):
    a = login("approver1")
    assert a.get(f"/api/pos/{po1}").status_code == 200                    # rule 7: sees submitted
    assert a.put(f"/api/pos/{po1}", json={"total": "1"}).status_code == 403


def test_reject_needs_reason_then_creator_resubmits(login, po1):
    a, c1 = login("approver1"), login("creator1")
    assert a.post(f"/api/pos/{po1}/reject", json={}).status_code == 422          # rule 6
    assert a.post(f"/api/pos/{po1}/reject", json={"reason": "   "}).status_code == 422
    r = a.post(f"/api/pos/{po1}/reject", json={"reason": "Serum rate should be 235.00"})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert r.json()["rejection_reason"] == "Serum rate should be 235.00"

    po = c1.get(f"/api/pos/{po1}").json()
    po["line_items"][4]["unit_price"] = "235.00"
    po["line_items"][4]["line_total"] = "94000.00"
    po["total"] = "2,50,000.00"  # 254200 - 98200 + 94000
    r = c1.put(f"/api/pos/{po1}", json=po)
    assert r.status_code == 200, r.text
    r = c1.post(f"/api/pos/{po1}/submit")
    assert r.status_code == 200 and r.json()["status"] == "SUBMITTED"
    actions = [h["action"] for h in r.json()["history"]]
    assert actions == ["CREATED", "SUBMITTED", "REJECTED", "EDITED", "RESUBMITTED"]
    rej = r.json()["history"][2]
    assert rej["by"] == "approver1" and rej["remark"] == "Serum rate should be 235.00" and rej["at"]


def test_approve_once_then_409(login, po1):
    a = login("approver1")
    r = a.post(f"/api/pos/{po1}/approve")
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"
    assert a.post(f"/api/pos/{po1}/approve").status_code == 409          # rule 5
    assert a.post(f"/api/pos/{po1}/reject", json={"reason": "late"}).status_code == 409
    assert login("creator1").put(f"/api/pos/{po1}", json={"total": "1"}).status_code == 409  # APPROVED is final


def test_lead_cannot_approve_own_po_but_approver_can(login):
    lead = login("lead1")
    r = upload(lead, "sample_2_mismatch.pdf")
    assert r.status_code == 201
    po = r.json()["po"]
    assert po["checks"]["ok_to_submit"] is False                        # 1,42,500 vs 1,24,500
    assert lead.post(f"/api/pos/{po['id']}/submit").status_code == 422  # blocked until fixed
    po["total"] = "INR 1,24,500"
    assert lead.put(f"/api/pos/{po['id']}", json=po).status_code == 200
    assert lead.post(f"/api/pos/{po['id']}/submit").status_code == 200
    assert lead.post(f"/api/pos/{po['id']}/approve").status_code == 403  # rule 3, despite Approver role
    assert lead.post(f"/api/pos/{po['id']}/reject", json={"reason": "x"}).status_code == 403
    assert login("approver1").post(f"/api/pos/{po['id']}/approve").status_code == 200


def test_lead_as_approver_can_decide_others(login):
    c2 = login("creator2")
    pos = c2.get("/api/pos").json()["mine"]
    draft = next(p for p in pos if p["status"] == "DRAFT")
    r = c2.put(f"/api/pos/{draft['id']}", json={
        "po_number": "PO-2026-005", "po_date": "22-11-2026", "vendor_name": "Green Leaf Naturals",
        "total": "Rs. 1,91,400.00", "line_items": [
            {"sku": "HY-305", "description": "Niacinamide Face Toner 150ml", "quantity": "600", "unit_price": "88", "line_total": "52,800.00"},
            {"sku": "HY-311", "description": "Ceramide Moisturiser 50g", "quantity": "450", "unit_price": "132", "line_total": "59,400.00"},
            {"sku": "MC-042", "description": "Coffee Lip Balm 4.5g", "quantity": "1,200", "unit_price": "28.50", "line_total": "34,200.00"},
            {"sku": "HY-320", "description": "Hyaluronic Sheet Mask 25ml", "quantity": "1,000", "unit_price": "45.00", "line_total": "45,000.00"},
        ]})
    assert r.status_code == 200, r.text
    assert r.json()["checks"]["ok_to_submit"] is True
    assert c2.post(f"/api/pos/{draft['id']}/submit").status_code == 200
    queue = login("lead1").get("/api/pos").json()["queue"]
    assert any(p["id"] == draft["id"] for p in queue)
    assert login("lead1").post(f"/api/pos/{draft['id']}/approve").status_code == 200


def test_non_pdf_rejected(login):
    r = login("creator1").post("/api/pos", files={"file": ("x.pdf", b"hello", "application/pdf")})
    assert r.status_code == 415


def test_approver_only_user_cannot_upload(login):
    assert upload(login("approver1"), "sample_1_digital.pdf").status_code == 403


def test_history_is_append_only_in_the_database(app, po1):
    from app.db import engine
    for stmt in ("UPDATE po_history SET remark='x'", "DELETE FROM po_history"):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(stmt))


def test_html_pages_render(login, po1):
    for user in ("creator1", "approver1"):
        c = login(user)
        assert c.get("/pos").status_code == 200
        r = c.get(f"/pos/{po1}")
        assert r.status_code == 200 and "Action history" in r.text
    assert login("creator2").get(f"/pos/{po1}").status_code == 404
    assert "Traceback" not in login("creator2").get(f"/pos/{po1}").text
