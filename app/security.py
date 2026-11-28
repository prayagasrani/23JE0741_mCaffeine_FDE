"""Authentication: 'who is calling?'.

Production uses Supabase Auth (AUTH_PROVIDER=supabase): Supabase stores and checks
the password and issues the access token; we map its user id to our `users` row,
which carries the roles. AUTH_PROVIDER=local keeps a bcrypt check in our own table
so the app and the tests can run offline.

Authorization - 'may this user do this?' - lives in permissions.py either way.
"""
from __future__ import annotations

from dataclasses import dataclass

import bcrypt
from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import supabase_auth
from .config import settings
from .db import User
from .errors import AppError

# A real hash of a random string, so a login for an unknown user costs the same
# time as a wrong password (no username enumeration by timing). Local mode only.
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt()).decode()


@dataclass
class LoginResult:
    user: User
    access_token: str | None = None  # Supabase access token (JWT), usable as a Bearer token on /api


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, password_hash: str | None) -> bool:
    data = password.encode("utf-8")
    if not password_hash or len(data) > 72:  # bcrypt's input limit; refuse rather than truncate
        return False
    try:
        return bcrypt.checkpw(data, password_hash.encode())
    except ValueError:
        return False


def _find_local_user(db: Session, identifier: str) -> User | None:
    ident = identifier.strip().lower()
    return db.scalar(select(User).where(or_(User.username == ident, func.lower(User.email) == ident)))


def authenticate(db: Session, identifier: str, password: str) -> LoginResult | None:
    """Username or email + password. Returns None for wrong credentials."""
    user = _find_local_user(db, identifier)
    if settings.auth_provider != "supabase":
        if user is None:
            verify_password(password, _DUMMY_HASH)
            return None
        return LoginResult(user) if verify_password(password, user.password_hash) else None

    # --- Supabase Auth ---
    email = user.email if user and user.email else (identifier.strip() if "@" in identifier else None)
    if not email or not password:
        return None
    auth_user = supabase_auth.sign_in_with_password(email, password)
    if auth_user is None:
        return None
    if user is None or (user.auth_user_id and user.auth_user_id != auth_user.id):
        # Valid Supabase account (e.g. someone used a public sign-up) but no role here.
        raise AppError(403, "Your login works, but you have no access to PO Desk. Ask an admin to assign a role.")
    if not user.auth_user_id:  # first Supabase login for a user created before linking
        user.auth_user_id = auth_user.id
        db.commit()
    return LoginResult(user, auth_user.access_token)


def _bearer_user(request: Request, db: Session) -> User | None:
    header = request.headers.get("authorization", "")
    if settings.auth_provider != "supabase" or not header.lower().startswith("bearer "):
        return None
    sub = supabase_auth.verify_access_token(header[7:].strip())
    if not sub:
        raise AppError(401, "Your access token is invalid or has expired. Log in again.")
    return db.scalar(select(User).where(User.auth_user_id == sub))


def current_user_or_none(request: Request, db: Session) -> User | None:
    # 1) API clients may send a Supabase access token: Authorization: Bearer <jwt>
    if settings.auth_provider == "supabase" and request.headers.get("authorization"):
        return _bearer_user(request, db)
    # 2) Browsers use the signed session cookie set at login.
    uid = request.session.get("uid")
    if not isinstance(uid, int):
        return None
    # Re-read from the DB on every request: a removed user or changed role
    # takes effect immediately, not when their cookie expires.
    return db.get(User, uid)


def require_user(request: Request, db: Session) -> User:
    user = current_user_or_none(request, db)
    if user is None:
        raise AppError(401, "Please log in.")
    return user
