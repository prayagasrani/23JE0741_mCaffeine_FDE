from __future__ import annotations


class AppError(Exception):
    """An expected failure with an HTTP status and a message that is safe to show users."""

    def __init__(self, status: int, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details or {}
