"""Where original PDFs live.

Production: a *private* Supabase Storage bucket. The browser never gets a
permanent link; after the permission check the app hands out a signed URL that
expires in a few minutes.
Development/tests: a local folder (never used in production - config.py refuses).
"""
from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

import httpx

from .config import settings
from .errors import AppError

log = logging.getLogger("po.storage")
SIGNED_URL_SECONDS = 300


def new_key() -> str:
    # Never build keys from the user's filename: no path tricks, no collisions.
    return f"pos/{uuid.uuid4().hex}.pdf"


class LocalStorage:
    kind = "local"

    def __init__(self, root: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise AppError(400, "Invalid file key.")
        return p

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def delete(self, key: str) -> None:
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass

    def local_path(self, key: str) -> Path:
        return self._path(key)


class SupabaseStorage:
    kind = "supabase"

    def __init__(self, url: str, service_key: str, bucket: str):
        self.base = f"{url}/storage/v1"
        self.bucket = bucket
        from .supabase_auth import service_headers
        self.headers = service_headers(service_key)

    def put(self, key: str, data: bytes) -> None:
        try:
            r = httpx.post(f"{self.base}/object/{self.bucket}/{key}", content=data, timeout=30,
                           headers={**self.headers, "Content-Type": "application/pdf", "x-upsert": "false"})
        except httpx.HTTPError as exc:
            log.error("storage upload failed key=%s error=%s", key, exc)
            raise AppError(503, "File storage is not reachable right now. Please try again in a minute.")
        if r.status_code >= 300:
            log.error("storage upload failed key=%s status=%s body=%s", key, r.status_code, r.text[:300])
            raise AppError(503, "Could not save the PDF to file storage. Please try again.")

    def delete(self, key: str) -> None:
        try:
            httpx.request("DELETE", f"{self.base}/object/{self.bucket}", headers=self.headers,
                          json={"prefixes": [key]}, timeout=15)
        except httpx.HTTPError as exc:
            log.warning("storage delete failed key=%s error=%s", key, exc)

    def signed_url(self, key: str) -> str:
        try:
            r = httpx.post(f"{self.base}/object/sign/{self.bucket}/{key}", headers=self.headers,
                           json={"expiresIn": SIGNED_URL_SECONDS}, timeout=15)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            log.error("signing URL failed key=%s error=%s", key, exc)
            raise AppError(503, "Could not open the PDF from file storage right now.")
        signed = r.json().get("signedURL") or r.json().get("signedUrl")
        return f"{self.base}{signed}" if signed.startswith("/") else signed


def make_storage():
    if settings.storage_backend == "supabase":
        return SupabaseStorage(settings.supabase_url, settings.supabase_service_key, settings.supabase_bucket)
    return LocalStorage(settings.local_storage_dir)


storage = make_storage()
