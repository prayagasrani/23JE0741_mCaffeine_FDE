"""Thin client for Supabase Auth (GoTrue), the hosted service that owns passwords.

Who does what
-------------
Supabase Auth : stores the password (bcrypt inside Supabase), checks it at login,
                issues signed JWT access tokens.
This app      : maps the Supabase user id to a row in our `users` table, which
                holds the ROLES. Every authorization rule (permissions.py) is ours.
                A person who exists in Supabase Auth but has no row here gets no access.

Endpoints used
--------------
POST /auth/v1/token?grant_type=password   (anon key)     - sign in, returns access_token
POST /auth/v1/admin/users                 (service key)  - create the 4 test users
GET  /auth/v1/admin/users                 (service key)  - find an existing user by email
GET  /auth/v1/.well-known/jwks.json       (public)       - keys to verify access tokens
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx
import jwt

from .config import settings
from .errors import AppError

log = logging.getLogger("po.auth")

# One shared client (connection reuse). Tests swap it for a fake Supabase.
client = httpx.Client(timeout=10)
_jwks_cache: dict[str, jwt.PyJWKClient] = {}


@dataclass
class AuthUser:
    id: str
    email: str
    access_token: str | None = None


def _base() -> str:
    return f"{settings.supabase_url}/auth/v1"


def _anon_headers() -> dict:
    return {"apikey": settings.supabase_anon_key, "Content-Type": "application/json"}


def service_headers(key: str) -> dict:
    """Headers for server-side calls with the secret key.
    Legacy keys (service_role) are JWTs and also go in Authorization: Bearer.
    New-style keys (sb_secret_...) are not JWTs and must only be sent as `apikey`."""
    headers = {"apikey": key}
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _admin_headers() -> dict:
    return {**service_headers(settings.supabase_service_key), "Content-Type": "application/json"}


def sign_in_with_password(email: str, password: str) -> AuthUser | None:
    """Returns the Supabase user on success, None for wrong email/password."""
    try:
        r = client.post(f"{_base()}/token", params={"grant_type": "password"},
                        headers=_anon_headers(), json={"email": email, "password": password})
    except httpx.HTTPError as exc:
        log.error("supabase auth unreachable: %s", exc.__class__.__name__)
        raise AppError(503, "The login service is not reachable right now. Please try again in a minute.")
    if r.status_code == 200:
        body = r.json()
        u = body.get("user") or {}
        return AuthUser(id=u.get("id", ""), email=u.get("email", email), access_token=body.get("access_token"))
    if r.status_code == 429:
        raise AppError(429, "Too many login attempts. Please wait a minute and try again.")
    if r.status_code in (400, 401, 422):
        return None  # invalid credentials (Supabase doesn't say which part was wrong - good)
    log.error("supabase auth unexpected status=%s body=%s", r.status_code, r.text[:200])
    raise AppError(503, "The login service returned an error. Please try again.")


def admin_ensure_user(email: str, password: str) -> str:
    """Create a confirmed Supabase Auth user, or return the id of the existing one.
    Never changes an existing user's password."""
    r = client.post(f"{_base()}/admin/users", headers=_admin_headers(),
                    json={"email": email, "password": password, "email_confirm": True})
    if r.status_code in (200, 201):
        return r.json()["id"]
    if r.status_code in (400, 409, 422) and ("already" in r.text.lower() or "exists" in r.text.lower()):
        page = 1
        while page < 50:
            lr = client.get(f"{_base()}/admin/users", headers=_admin_headers(),
                            params={"page": page, "per_page": 200})
            lr.raise_for_status()
            users = lr.json().get("users", [])
            for u in users:
                if (u.get("email") or "").lower() == email.lower():
                    return u["id"]
            if len(users) < 200:
                break
            page += 1
    raise RuntimeError(f"could not create or find Supabase user {email}: {r.status_code} {r.text[:200]}")


def verify_access_token(token: str) -> str | None:
    """Check a Supabase access token's signature, expiry, audience and issuer.
    Returns the Supabase user id (the `sub` claim) or None if the token is not valid."""
    issuer = _base()
    try:
        if settings.supabase_jwt_secret:  # legacy projects: shared HS256 secret
            key, algs = settings.supabase_jwt_secret, ["HS256"]
        else:                             # current projects: asymmetric keys published as JWKS
            jwks = _jwks_cache.setdefault(issuer, jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json",
                                                                  cache_keys=True))
            key, algs = jwks.get_signing_key_from_jwt(token).key, ["ES256", "RS256"]
        claims = jwt.decode(token, key, algorithms=algs, audience="authenticated", issuer=issuer,
                            options={"require": ["exp", "sub"]})
    except jwt.PyJWTError as exc:
        log.info("rejected access token: %s", exc.__class__.__name__)
        return None
    return claims.get("sub")
