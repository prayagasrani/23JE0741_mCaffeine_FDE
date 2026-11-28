"""JSON API - the same operations as the web pages, for curl/Postman and tests.

    curl -c jar -H 'Content-Type: application/json' \
         -d '{"username":"creator1","password":"..."}' $URL/api/login
    curl -b jar -F file=@sample_1_digital.pdf $URL/api/pos
    curl -b jar -X POST $URL/api/pos/1/submit
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import services
from .config import settings
from .db import User
from .deps import current_user, get_db
from .errors import AppError
from .security import authenticate
from .storage import storage

router = APIRouter(prefix="/api")


@router.post("/login")
def api_login(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    ident = payload.get("username") or payload.get("email") or ""
    result = authenticate(db, str(ident), str(payload.get("password", "")))
    if result is None:
        raise AppError(401, "Wrong username or password.")
    user = result.user
    request.session.clear()
    request.session.update({"uid": user.id, "uname": user.username})
    body = {"username": user.username, "roles": user.role_label}
    if result.access_token:  # Supabase Auth: also usable as "Authorization: Bearer <token>"
        body["access_token"] = result.access_token
    return body


@router.post("/logout")
def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return {"username": user.username, "is_creator": user.is_creator, "is_approver": user.is_approver}


@router.get("/pos")
def api_list(user: User = Depends(current_user), db: Session = Depends(get_db)):
    lists = services.list_pos(db, user)
    brief = lambda po: {"id": po.id, "po_number": po.po_number, "vendor_name": po.vendor_name,
                        "status": po.status, "created_by": po.creator.username}
    return {k: [brief(p) for p in v] for k, v in lists.items()}


@router.post("/pos", status_code=201)
async def api_upload(file: UploadFile = File(...), user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    data = await file.read(settings.max_upload_bytes + 1)
    # Slow, blocking work (OCR) off the event loop - see web.upload.
    po, extracted = await run_in_threadpool(services.create_from_upload, db, user, file.filename or "upload.pdf", data)
    return {"po": services.po_to_dict(po, user), "extraction": extracted}


@router.get("/pos/{po_id}")
def api_get(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.po_to_dict(services.get_po(db, user, po_id), user)


@router.put("/pos/{po_id}")
def api_update(po_id: int, payload: dict = Body(...), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    items = [services.ItemInput(**{k: ("" if v is None else str(v)) for k, v in row.items()
                                   if k in services.ItemInput.__dataclass_fields__})
             for row in payload.get("line_items", []) if isinstance(row, dict)]
    s = lambda k: "" if payload.get(k) is None else str(payload.get(k))
    inp = services.POInput(po_number=s("po_number"), po_date=s("po_date"), vendor_name=s("vendor_name"),
                           total=s("total"), items=items)
    return services.po_to_dict(services.update_po(db, user, po_id, inp), user)


@router.post("/pos/{po_id}/submit")
def api_submit(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.po_to_dict(services.submit(db, user, po_id), user)


@router.post("/pos/{po_id}/approve")
def api_approve(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.po_to_dict(services.decide(db, user, po_id, approve=True), user)


@router.post("/pos/{po_id}/reject")
def api_reject(po_id: int, payload: dict = Body(default={}), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    reason = payload.get("reason") if isinstance(payload, dict) else None
    return services.po_to_dict(services.decide(db, user, po_id, approve=False,
                                               reason=str(reason) if reason is not None else None), user)


@router.get("/pos/{po_id}/pdf")
def api_pdf(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    po = services.pdf_location(db, user, po_id)
    if storage.kind == "supabase":
        return {"url": storage.signed_url(po.pdf_key), "expires_in_seconds": 300}
    return FileResponse(storage.local_path(po.pdf_key), media_type="application/pdf")
