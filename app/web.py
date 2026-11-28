"""HTML pages. Thin: they parse forms, call services, and render templates."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import permissions as perm
from . import services
from .config import settings
from .db import User
from .deps import current_user, get_db
from .errors import AppError
from .security import authenticate, current_user_or_none
from .storage import storage
from .templating import templates

router = APIRouter()


def _render(request: Request, name: str, ctx: dict, status: int = 200):
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def _safe_next(url: str | None) -> str:
    # Only allow local paths, so /login?next=https://evil.example can't redirect off-site.
    return url if url and url.startswith("/") and not url.startswith("//") else "/pos"


@router.get("/")
def home():
    return RedirectResponse("/pos", status_code=303)


@router.get("/login")
def login_page(request: Request, next: str | None = None, db: Session = Depends(get_db)):
    if current_user_or_none(request, db):
        return RedirectResponse(_safe_next(next), status_code=303)
    return _render(request, "login.html", {"user": None, "next": _safe_next(next), "error": None})


@router.post("/login")
def login_submit(request: Request, username: str = Form(""), password: str = Form(""),
                 next: str = Form("/pos"), db: Session = Depends(get_db)):
    try:
        result = authenticate(db, username, password)
        error, status = (None, 200) if result else ("Wrong username or password.", 401)
    except AppError as e:  # Supabase unreachable / rate limited / valid login without a role
        result, error, status = None, e.message, e.status
    if result is None:
        return _render(request, "login.html", {"user": None, "next": _safe_next(next),
                                               "error": error, "username": username}, status=status)
    user = result.user
    request.session.clear()  # fresh session on login (no session fixation)
    request.session.update({"uid": user.id, "uname": user.username})
    return RedirectResponse(_safe_next(next), status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@router.get("/pos")
def po_list(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _render(request, "list.html", {"user": user, "lists": services.list_pos(db, user)})


@router.get("/pos/new")
def upload_page(request: Request, user: User = Depends(current_user)):
    perm.ensure_creator_role(user)
    return _render(request, "upload.html", {"user": user, "error": None})


@router.post("/pos/upload")
async def upload(request: Request, file: UploadFile = File(...), user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    data = await file.read(settings.max_upload_bytes + 1)
    try:
        # PDF reading / OCR is slow, blocking work: run it in a worker thread so the server
        # keeps answering other requests (and Render's /health check) meanwhile.
        po, _ = await run_in_threadpool(services.create_from_upload, db, user, file.filename or "upload.pdf", data)
    except AppError as e:
        if e.status in (409, 413, 415, 422):
            return _render(request, "upload.html", {"user": user, "error": e.message}, status=e.status)
        raise
    return RedirectResponse(f"/pos/{po.id}", status_code=303)


def _po_page(request: Request, db: Session, user: User, po_id: int, *, form=None,
             field_errors=None, banner=None, status: int = 200):
    po = services.get_po(db, user, po_id)
    report = services.report_for(po)
    extraction = json.loads(po.extraction_json) if po.extraction_json else None
    return _render(request, "po.html", {
        "user": user, "po": po, "report": report, "bad": report.bad_fields | set((field_errors or {}).keys()),
        "field_errors": field_errors or {}, "actions": perm.allowed_actions(user, po),
        "extraction": extraction, "form": form, "banner": banner,
    }, status=status)


@router.get("/pos/{po_id}")
def po_detail(request: Request, po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _po_page(request, db, user, po_id)


@router.post("/pos/{po_id}/edit")
async def po_edit(request: Request, po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form = await request.form()
    cols = {k: form.getlist(f"{k}[]") for k in ("sku", "description", "quantity", "unit_price", "line_total")}
    n = max((len(v) for v in cols.values()), default=0)
    get = lambda k, i: cols[k][i] if i < len(cols[k]) else ""
    items = [services.ItemInput(get("sku", i), get("description", i), get("quantity", i),
                                get("unit_price", i), get("line_total", i)) for i in range(n)]
    inp = services.POInput(po_number=str(form.get("po_number", "")), po_date=str(form.get("po_date", "")),
                           vendor_name=str(form.get("vendor_name", "")), total=str(form.get("total", "")),
                           items=items)
    try:
        await run_in_threadpool(services.update_po, db, user, po_id, inp)  # DB round trips: keep the loop free
    except AppError as e:
        if e.status in (409, 422):  # show the user's own values back with the problem highlighted
            errors = e.details.get("field_errors") or {e.details.get("field", "po_number"): e.message}
            return _po_page(request, db, user, po_id, form=inp, field_errors=errors,
                            banner=("error", e.message), status=e.status)
        raise
    if form.get("action") == "submit":
        return po_submit(request, po_id, user, db)
    return RedirectResponse(f"/pos/{po_id}?saved=1", status_code=303)


@router.post("/pos/{po_id}/submit")
def po_submit(request: Request, po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        services.submit(db, user, po_id)
    except AppError as e:
        if e.status == 422:  # redirect (not render) so a page refresh doesn't re-post the form
            return RedirectResponse(f"/pos/{po_id}?blocked=1", status_code=303)
        raise
    return RedirectResponse(f"/pos/{po_id}", status_code=303)


@router.post("/pos/{po_id}/approve")
def po_approve(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    services.decide(db, user, po_id, approve=True)
    return RedirectResponse(f"/pos/{po_id}", status_code=303)


@router.post("/pos/{po_id}/reject")
def po_reject(request: Request, po_id: int, reason: str = Form(""), user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    try:
        services.decide(db, user, po_id, approve=False, reason=reason)
    except AppError as e:
        if e.status == 422:
            return _po_page(request, db, user, po_id, banner=("error", e.message), status=422)
        raise
    return RedirectResponse(f"/pos/{po_id}", status_code=303)


@router.get("/pos/{po_id}/pdf")
def po_pdf(po_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    po = services.pdf_location(db, user, po_id)  # permission check first
    if storage.kind == "supabase":
        return RedirectResponse(storage.signed_url(po.pdf_key), status_code=303)
    return FileResponse(storage.local_path(po.pdf_key), media_type="application/pdf",
                        content_disposition_type="inline", filename=po.pdf_filename or "po.pdf")
