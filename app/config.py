"""All configuration comes from environment variables (see .env.example).

No secret has a default value. In production the app refuses to start without
them instead of silently running with something insecure.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

try:  # local development convenience; on Render the variables come from the dashboard
    from dotenv import load_dotenv
    load_dotenv(override=False)
except ImportError:
    pass


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    app_env: str
    database_url: str
    secret_key: str
    storage_backend: str
    local_storage_dir: str
    supabase_url: str
    supabase_service_key: str
    supabase_bucket: str
    ocr_enabled: bool
    seed_password: str
    auth_provider: str = "local"        # "supabase" in production, "local" (bcrypt) for offline dev/tests
    supabase_anon_key: str = ""
    supabase_jwt_secret: str = ""       # only for older projects that sign tokens with HS256
    seed_email_domain: str = "podesk.example.com"
    max_upload_bytes: int = 5 * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


def _normalise_db_url(url: str) -> str:
    # Supabase / Neon hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _normalise_supabase_url(url: str) -> str:
    # People often paste the Data API URL (https://<ref>.supabase.co/rest/v1/).
    # Auth and Storage live at other paths, so keep only https://<ref>.supabase.co
    from urllib.parse import urlsplit
    url = url.strip()
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else url.rstrip("/")


def load_settings() -> Settings:
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    s = Settings(
        app_env=app_env,
        database_url=_normalise_db_url(os.getenv("DATABASE_URL", "sqlite:///./local.db")),
        secret_key=os.getenv("SECRET_KEY", ""),
        storage_backend=os.getenv("STORAGE_BACKEND", "local").strip().lower(),
        local_storage_dir=os.getenv("LOCAL_STORAGE_DIR", "./local_storage"),
        supabase_url=_normalise_supabase_url(os.getenv("SUPABASE_URL", "")),
        supabase_service_key=os.getenv("SUPABASE_SERVICE_KEY", ""),
        supabase_bucket=os.getenv("SUPABASE_BUCKET", "po-pdfs"),
        ocr_enabled=_bool("OCR_ENABLED", True),
        seed_password=os.getenv("SEED_PASSWORD", ""),
        auth_provider=os.getenv("AUTH_PROVIDER", "supabase" if app_env == "production" else "local").strip().lower(),
        supabase_anon_key=os.getenv("SUPABASE_ANON_KEY", ""),
        supabase_jwt_secret=os.getenv("SUPABASE_JWT_SECRET", ""),
        seed_email_domain=os.getenv("SEED_EMAIL_DOMAIN", "podesk.example.com").strip(),
    )
    problems = []
    if s.is_production:
        if len(s.secret_key) < 32:
            problems.append("SECRET_KEY must be set (32+ random characters)")
        if s.database_url.startswith("sqlite"):
            problems.append("DATABASE_URL must point to the hosted Postgres database")
        if s.storage_backend != "supabase":
            problems.append("STORAGE_BACKEND must be 'supabase' (server disk is wiped on restart)")
        if s.storage_backend == "supabase" and not (s.supabase_url and s.supabase_service_key):
            problems.append("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set")
        if s.auth_provider != "supabase":
            problems.append("AUTH_PROVIDER must be 'supabase' in production")
    if s.auth_provider not in {"supabase", "local"}:
        problems.append("AUTH_PROVIDER must be 'supabase' or 'local'")
    if s.auth_provider == "supabase" and not (s.supabase_url and s.supabase_anon_key and s.supabase_service_key):
        problems.append("Supabase Auth needs SUPABASE_URL, SUPABASE_ANON_KEY and SUPABASE_SERVICE_KEY")
    if problems:
        raise RuntimeError("Configuration error: " + "; ".join(problems))
    if not s.secret_key:
        # Development only: a throwaway key, so local sessions reset on restart.
        s.secret_key = os.urandom(32).hex()
    return s


settings = load_settings()
