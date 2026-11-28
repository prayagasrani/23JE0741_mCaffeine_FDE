from collections.abc import Iterator

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from .db import SessionLocal, User
from .security import require_user


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Every protected route depends on this: no valid session -> 401."""
    return require_user(request, db)
