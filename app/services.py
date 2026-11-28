"""Business operations. Both the HTML pages (web.py) and the JSON API (api.py)
call these functions, so every rule is enforced in exactly one place no matter
how the request arrives.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import permissions as perm
from .checks import CheckReport, Item, run_checks
from .config import settings
from .db import (APPROVED, DRAFT, REJECTED, SUBMITTED, ActionHistory, LineItem,
                 PurchaseOrder, User)
from .errors import AppError
from .extraction.normalize import parse_date, parse_money_to_paise, parse_quantity
from .extraction.pdf import PdfError, extract, result_to_dict
from .storage import new_key, storage

log = logging.getLogger("po.services")


# ---------------------------------------------------------------- helpers

def normalise_po_number(value: str | None) -> str | None:
    if value is None:
        return None
    v = "".join(str(value).split()).upper()
    return v or None


def _history(db: Session, po: PurchaseOrder, user: User, action: str,
             from_status: str | None, to_status: str | None, remark: str | None = None) -> None:
    db.add(ActionHistory(po_id=po.id, actor_id=user.id, action=action,
                         from_status=from_status, to_status=to_status, remark=remark))


def _po_number_taken(db: Session, number: str, exclude_id: int | None = None) -> bool:
    q = select(PurchaseOrder.id).where(PurchaseOrder.po_number == number)
    if exclude_id is not None:
        q = q.where(PurchaseOrder.id != exclude_id)
    return db.scalar(q) is not None


def _duplicate_error(number: str) -> AppError:
    # Deliberately says nothing about whose PO it is or what it contains.
    return AppError(409, f"PO number {number} already exists. Duplicate POs can't be saved.",
                    {"field": "po_number"})


def report_for(po: PurchaseOrder) -> CheckReport:
    return run_checks(
        po.po_number, po.po_date, po.vendor_name, po.total_paise,
        [Item(i.sku, i.description, i.quantity, i.unit_price_paise, i.line_total_paise) for i in po.items],
    )


def get_po(db: Session, user: User, po_id: int) -> PurchaseOrder:
    return perm.ensure_can_view(user, db.get(PurchaseOrder, po_id))


# ---------------------------------------------------------------- listing

def list_pos(db: Session, user: User) -> dict[str, list[PurchaseOrder]]:
    out: dict[str, list[PurchaseOrder]] = {"mine": [], "queue": [], "decided": []}
    if user.is_creator:
        out["mine"] = list(db.scalars(select(PurchaseOrder).where(PurchaseOrder.created_by == user.id)
                                      .order_by(PurchaseOrder.id.desc())))
    if user.is_approver:
        others = PurchaseOrder.created_by != user.id
        out["queue"] = list(db.scalars(select(PurchaseOrder).where(others, PurchaseOrder.status == SUBMITTED)
                                       .order_by(PurchaseOrder.updated_at)))
        out["decided"] = list(db.scalars(select(PurchaseOrder)
                                         .where(others, PurchaseOrder.status.in_((APPROVED, REJECTED)))
                                         .order_by(PurchaseOrder.updated_at.desc()).limit(50)))
    return out


# ---------------------------------------------------------------- upload

def create_from_upload(db: Session, user: User, filename: str, data: bytes) -> tuple[PurchaseOrder, dict]:
    perm.ensure_creator_role(user)
    if not data:
        raise AppError(422, "The file is empty.")
    if len(data) > settings.max_upload_bytes:
        raise AppError(413, "The PDF is larger than 5 MB.")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        raise AppError(415, "That file is not a PDF.")

    try:
        result = extract(data, ocr_enabled=settings.ocr_enabled)
    except PdfError:
        raise AppError(422, "This PDF could not be opened (it may be damaged or password-protected).")
    extracted = result_to_dict(result)
    parsed = result.parsed

    number = normalise_po_number(parsed.po_number) if parsed else None
    if number and _po_number_taken(db, number):
        log.info("duplicate upload blocked po_number=%s user=%s", number, user.username)
        raise _duplicate_error(number)

    key = new_key()
    storage.put(key, data)
    safe_name = os.path.basename(filename or "upload.pdf")[:255]
    po = PurchaseOrder(
        po_number=number,
        po_date=parse_date(parsed.po_date_iso) if parsed else None,
        vendor_name=(parsed.vendor_name or None) if parsed else None,
        total_paise=parsed.total_paise if parsed else None,
        status=DRAFT, created_by=user.id,
        pdf_key=key, pdf_filename=safe_name, pdf_size=len(data),
        extraction_method=result.method,
        extraction_message=result.message,
        extraction_json=json.dumps(extracted, ensure_ascii=False),
    )
    if parsed:
        for n, it in enumerate(parsed.items):
            po.items.append(LineItem(position=n, sku=it.sku, description=it.description,
                                     quantity=it.quantity, unit_price_paise=it.unit_price_paise,
                                     line_total_paise=it.line_total_paise))
    try:
        db.add(po)
        db.flush()
        _history(db, po, user, "CREATED", None, DRAFT,
                 f"Uploaded {safe_name}; extraction: {result.method}")
        db.commit()
    except IntegrityError:
        # Lost a race with another upload of the same number: the UNIQUE constraint wins.
        db.rollback()
        storage.delete(key)
        raise _duplicate_error(number or "")
    log.info("po created id=%s po_number=%s method=%s user=%s", po.id, number, result.method, user.username)
    return po, extracted


# ---------------------------------------------------------------- edit

@dataclass
class ItemInput:
    sku: str = ""
    description: str = ""
    quantity: str = ""
    unit_price: str = ""
    line_total: str = ""

    def is_blank(self) -> bool:
        return not any(str(v).strip() for v in (self.sku, self.description, self.quantity,
                                                 self.unit_price, self.line_total))


@dataclass
class POInput:
    po_number: str = ""
    po_date: str = ""
    vendor_name: str = ""
    total: str = ""
    items: list[ItemInput] = field(default_factory=list)


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def update_po(db: Session, user: User, po_id: int, inp: POInput) -> PurchaseOrder:
    po = db.get(PurchaseOrder, po_id)
    perm.ensure_can_view(user, po)
    perm.ensure_can_edit(user, po)

    errors: dict[str, str] = {}
    number = normalise_po_number(inp.po_number)
    po_date = None
    if _s(inp.po_date):
        po_date = parse_date(_s(inp.po_date))
        if po_date is None:
            errors["po_date"] = "Use DD-MM-YYYY, e.g. 15-11-2026."
    total = None
    if _s(inp.total):
        total = parse_money_to_paise(_s(inp.total))
        if total is None:
            errors["total"] = "Not a valid amount."

    items: list[LineItem] = []
    rows = [r for r in inp.items if not r.is_blank()]
    for i, r in enumerate(rows):
        qty = parse_quantity(_s(r.quantity)) if _s(r.quantity) else None
        if _s(r.quantity) and qty is None:
            errors[f"items.{i}.quantity"] = "Whole number expected."
        price = parse_money_to_paise(_s(r.unit_price)) if _s(r.unit_price) else None
        if _s(r.unit_price) and price is None:
            errors[f"items.{i}.unit_price"] = "Not a valid amount."
        line_total = parse_money_to_paise(_s(r.line_total)) if _s(r.line_total) else None
        if _s(r.line_total) and line_total is None:
            errors[f"items.{i}.line_total"] = "Not a valid amount."
        items.append(LineItem(position=i, sku=_s(r.sku) or None, description=_s(r.description) or None,
                              quantity=qty, unit_price_paise=price, line_total_paise=line_total))
    if errors:
        raise AppError(422, "Some values could not be understood. Please correct the highlighted fields.",
                       {"field_errors": errors})

    if number and number != po.po_number and _po_number_taken(db, number, exclude_id=po.id):
        raise _duplicate_error(number)

    po.po_number = number
    po.po_date = po_date
    po.vendor_name = _s(inp.vendor_name) or None
    po.total_paise = total
    po.items.clear()
    db.flush()
    po.items.extend(items)
    if po.extraction_method is None:
        po.extraction_method = "manual"
    try:
        _history(db, po, user, "EDITED", po.status, po.status)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _duplicate_error(number or "")
    db.refresh(po)
    return po


# ---------------------------------------------------------------- workflow

def submit(db: Session, user: User, po_id: int) -> PurchaseOrder:
    po = db.get(PurchaseOrder, po_id)
    perm.ensure_can_submit(user, po)
    # Checks run again here on what is stored, whatever the browser sent or showed.
    report = report_for(po)
    if not report.ok_to_submit:
        raise AppError(422, "This PO can't be submitted until the highlighted problems are fixed.",
                       {"checks": report.to_dict()})
    from_status = po.status
    # Conditional update: only one of two simultaneous submits can win.
    res = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.created_by == user.id,
               PurchaseOrder.status.in_(perm.EDITABLE))
        .values(status=SUBMITTED, rejection_reason=None)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        raise AppError(409, "This PO was changed by someone else. Reload the page.")
    _history(db, po, user, "RESUBMITTED" if from_status == REJECTED else "SUBMITTED", from_status, SUBMITTED)
    db.commit()
    db.refresh(po)
    log.info("po submitted id=%s user=%s", po.id, user.username)
    return po


def decide(db: Session, user: User, po_id: int, approve: bool, reason: str | None = None) -> PurchaseOrder:
    po = perm.ensure_can_decide(user, db.get(PurchaseOrder, po_id))
    reason = (reason or "").strip()
    if not approve and not reason:
        raise AppError(422, "A reason is required to reject a PO.", {"field": "reason"})
    new_status = APPROVED if approve else REJECTED
    # Atomic: UPDATE ... WHERE status='SUBMITTED'. If two approvers click at the
    # same moment, the database lets exactly one row update succeed.
    res = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.status == SUBMITTED,
               PurchaseOrder.created_by != user.id)
        .values(status=new_status, rejection_reason=None if approve else reason)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        db.rollback()
        raise AppError(409, "This PO has already been decided.")
    _history(db, po, user, new_status, SUBMITTED, new_status, None if approve else reason)
    db.commit()
    db.refresh(po)
    log.info("po %s id=%s user=%s", new_status.lower(), po.id, user.username)
    return po


def pdf_location(db: Session, user: User, po_id: int):
    po = get_po(db, user, po_id)
    if not po.pdf_key:
        raise AppError(404, "No PDF is attached to this PO.")
    return po


# ---------------------------------------------------------------- serialisation (API)

def po_to_dict(po: PurchaseOrder, user: User) -> dict:
    from .extraction.normalize import paise_to_plain as plain
    report = report_for(po)
    return {
        "id": po.id,
        "po_number": po.po_number,
        "po_date": po.po_date.isoformat() if po.po_date else None,
        "vendor_name": po.vendor_name,
        "total": plain(po.total_paise) if po.total_paise is not None else None,
        "status": po.status,
        "created_by": po.creator.username,
        "rejection_reason": po.rejection_reason,
        "extraction_method": po.extraction_method,
        "extraction_message": po.extraction_message,
        "pdf_filename": po.pdf_filename,
        "line_items": [{
            "sku": i.sku, "description": i.description, "quantity": i.quantity,
            "unit_price": plain(i.unit_price_paise) if i.unit_price_paise is not None else None,
            "line_total": plain(i.line_total_paise) if i.line_total_paise is not None else None,
        } for i in po.items],
        "checks": report.to_dict(),
        "allowed_actions": perm.allowed_actions(user, po),
        "history": [{
            "action": h.action, "by": h.actor.username, "from": h.from_status, "to": h.to_status,
            "remark": h.remark, "at": h.created_at.isoformat() if h.created_at else None,
        } for h in po.history],
    }


__all__ = ["create_from_upload", "update_po", "submit", "decide", "list_pos", "get_po",
           "report_for", "po_to_dict", "pdf_location", "POInput", "ItemInput"]
