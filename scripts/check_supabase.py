"""End-to-end check of YOUR Supabase project, using the values in .env.

    python scripts/check_supabase.py

It creates the tables and the 4 test users if missing (same as app startup), then:
  1. Database   - connects, checks the UNIQUE constraint and the append-only trigger.
  2. Auth       - logs each test user in through Supabase Auth and verifies the token.
  3. Storage    - uploads a tiny PDF to the private bucket, opens it via a signed URL,
                  confirms the plain public URL is refused, then deletes it.
Prints PASS/FAIL per step. Never prints keys or passwords.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import settings  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name, fn):
    try:
        detail = fn() or ""
        results.append((name, True, detail))
    except Exception as exc:  # report and carry on with the other checks
        results.append((name, False, f"{exc.__class__.__name__}: {str(exc)[:200]}"))


def db_check():
    from app.db import engine, init_db
    if engine.dialect.name != "postgresql":
        raise RuntimeError(f"DATABASE_URL is {engine.dialect.name}, expected the Supabase Postgres URL")
    init_db()
    with engine.connect() as c:
        version = c.execute(text("select version()")).scalar().split(",")[0]
        uq = c.execute(text("select count(*) from pg_constraint where conname='purchase_orders_po_number_key'")).scalar()
        trg = c.execute(text("select count(*) from pg_trigger where tgname='po_history_no_change'")).scalar()
    if not (uq and trg):
        raise RuntimeError("unique constraint or history trigger missing")
    return f"{version}; UNIQUE(po_number) + append-only trigger present"


def auth_check():
    from app import supabase_auth
    from app.seed import seed_users
    if settings.auth_provider != "supabase":
        raise RuntimeError("AUTH_PROVIDER is not 'supabase' in .env")
    seed_users()
    ok = []
    for username in ("creator1", "creator2", "approver1", "lead1"):
        email = f"{username}@{settings.seed_email_domain}"
        u = supabase_auth.sign_in_with_password(email, settings.seed_password)
        if u is None:
            raise RuntimeError(f"{username}: Supabase rejected SEED_PASSWORD (user created earlier with another password?)")
        if supabase_auth.verify_access_token(u.access_token) != u.id:
            raise RuntimeError(f"{username}: access token did not verify (check SUPABASE_JWT_SECRET / JWKS)")
        ok.append(username)
    return "signed in + token verified: " + ", ".join(ok)


def storage_check():
    from app.storage import SupabaseStorage
    s = SupabaseStorage(settings.supabase_url, settings.supabase_service_key, settings.supabase_bucket)
    key = f"healthcheck/{uuid.uuid4().hex}.pdf"
    pdf = b"%PDF-1.4\n% po-desk storage check\n%%EOF\n"
    s.put(key, pdf)
    try:
        got = httpx.get(s.signed_url(key), timeout=15)
        if got.status_code != 200 or got.content != pdf:
            raise RuntimeError(f"signed URL returned {got.status_code}")
        public = httpx.get(f"{s.base}/object/public/{s.bucket}/{key}", timeout=15)
        privacy = "bucket is private" if public.status_code >= 400 else "WARNING: bucket is PUBLIC - make it private"
    finally:
        s.delete(key)
    return f"upload + signed URL + delete OK; {privacy}"


if __name__ == "__main__":
    check("Database (Supabase Postgres)", db_check)
    check("Auth (Supabase Auth)", auth_check)
    check("Storage (private bucket)", storage_check)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)
