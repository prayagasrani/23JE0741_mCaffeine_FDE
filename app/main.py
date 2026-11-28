"""App entry point: middleware, error handling, /health, startup."""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .config import settings
from .db import engine, init_db
from .errors import AppError
from .logging_setup import request_id_var, setup_logging
from .seed import seed_users
from .templating import templates

setup_logging()
log = logging.getLogger("po.app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("starting env=%s db=%s storage=%s ocr=%s", settings.app_env, engine.dialect.name,
             settings.storage_backend, settings.ocr_enabled)
    try:
        init_db()
        seed_users()
    except Exception:
        # Keep the process up so /health can report the problem instead of a crash loop.
        log.exception("database initialisation failed")
    yield


app = FastAPI(title="PEP Brands PO Desk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="po_session",
    max_age=8 * 3600,
    same_site="lax",            # cookie isn't sent on cross-site POSTs -> basic CSRF protection
    https_only=settings.is_production,
)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = uuid.uuid4().hex[:8]
    token = request_id_var.set(rid)
    start = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    ms = (time.perf_counter() - start) * 1000
    request_id_var.set(rid)
    if request.url.path != "/health" or response.status_code != 200:
        log.info("%s %s -> %s %.0fms user=%s", request.method, request.url.path,
                 response.status_code, ms, request.scope.get("session", {}).get("uname", "-"))
    request_id_var.set("-")
    response.headers["X-Request-ID"] = rid
    return response


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or request.url.path == "/health"


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    if exc.status >= 500:
        log.error("app error %s: %s", exc.status, exc.message)
    if _wants_json(request):
        return JSONResponse({"error": exc.message, **exc.details}, status_code=exc.status)
    if exc.status == 401:
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    return templates.TemplateResponse(request, "error.html",
                                      {"status": exc.status, "message": exc.message,
                                       "ref": request_id_var.get(), "user": None},
                                      status_code=exc.status)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    msg = "Page not found." if exc.status_code == 404 else (exc.detail or "Request failed.")
    return await app_error_handler(request, AppError(exc.status_code, str(msg)))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return await app_error_handler(request, AppError(422, "Some required information was missing from the request."))


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    # Full stack trace to the logs; never to the user.
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return await app_error_handler(
        request, AppError(500, "Something went wrong on our side. Please try again; "
                               "if it keeps happening, share the reference below with the tech team."))


@app.get("/health")
def health():
    """OK only if the app is up AND the database answers. Used by Render's health check."""
    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        log.error("health check: database unreachable: %s", exc.__class__.__name__)
        return JSONResponse({"status": "error", "database": "unreachable"}, status_code=503)
    return {"status": "ok", "database": "ok", "db_ms": round((time.perf_counter() - started) * 1000)}


from . import api, web  # noqa: E402  (routes register themselves on import)

app.include_router(api.router)
app.include_router(web.router)
