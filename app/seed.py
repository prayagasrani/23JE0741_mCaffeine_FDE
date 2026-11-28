"""Creates the four test users from section 3 if they don't exist yet.

The password is read from SEED_PASSWORD (env), never from code. Runs on startup
(Render's free tier has no shell) and is also available as `python -m app.seed`.

With AUTH_PROVIDER=supabase each user is created in Supabase Auth (confirmed,
via the admin API) and linked by its Supabase id; Supabase stores the password.
With AUTH_PROVIDER=local the bcrypt hash is stored in our own table.
Existing users and their passwords are never changed.
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from . import supabase_auth
from .config import settings
from .db import SessionLocal, User, init_db
from .security import hash_password

log = logging.getLogger("po.seed")

USERS = [
    # username,  full name,      creator, approver
    ("creator1", "Creator One", True, False),
    ("creator2", "Creator Two", True, False),
    ("approver1", "Approver One", False, True),
    ("lead1", "Lead One", True, True),
]


def seed_users(password: str | None = None, session_factory=SessionLocal) -> int:
    password = password or settings.seed_password
    if not password:
        log.warning("SEED_PASSWORD not set; test users were not created")
        return 0
    use_supabase = settings.auth_provider == "supabase"
    changed = 0
    with session_factory() as db:
        for username, name, is_creator, is_approver in USERS:
            user = db.scalar(select(User).where(User.username == username))
            if user is None:
                user = User(username=username, full_name=name, is_creator=is_creator, is_approver=is_approver,
                            password_hash=None if use_supabase else hash_password(password))
                db.add(user)
                changed += 1
            if not user.email:
                user.email = f"{username}@{settings.seed_email_domain}"
            if use_supabase and not user.auth_user_id:
                user.auth_user_id = supabase_auth.admin_ensure_user(user.email, password)
                changed += 1
        db.commit()
    if changed:
        log.info("seeded/linked %d test user record(s) (auth=%s)", changed, settings.auth_provider)
    return changed


if __name__ == "__main__":
    from .logging_setup import setup_logging
    setup_logging()
    init_db()
    print(f"changed {seed_users()} user record(s)")
