import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
PASSWORD = "test-password-123"

# Configure the app for tests BEFORE it is imported: throwaway DB + local folder storage.
# Default is SQLite; set TEST_DATABASE_URL to an EMPTY Postgres database to run the
# same suite against Postgres (tables are created fresh, so never point it at real data).
_tmp = tempfile.mkdtemp(prefix="po-tests-")
os.environ.update({
    "APP_ENV": "test",
    "DATABASE_URL": os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    "STORAGE_BACKEND": "local",
    "LOCAL_STORAGE_DIR": f"{_tmp}/files",
    "SEED_PASSWORD": PASSWORD,
    "OCR_ENABLED": "false",
    "SECRET_KEY": "x" * 40,
    # Tests must never reach the real Supabase project, whatever .env says.
    # (Variables set here win: python-dotenv doesn't override existing ones.)
    "AUTH_PROVIDER": "local",
    "SUPABASE_URL": "",
    "SUPABASE_ANON_KEY": "",
    "SUPABASE_SERVICE_KEY": "",
    "SUPABASE_JWT_SECRET": "",
})
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def app():
    from app.main import app as fastapi_app
    yield fastapi_app
    shutil.rmtree(_tmp, ignore_errors=True)


@pytest.fixture(scope="session")
def anon(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:  # runs startup: create tables + seed the 4 users
        yield c


@pytest.fixture(scope="session")
def login(app, anon):
    from fastapi.testclient import TestClient
    clients = {}

    def _login(username):
        if username not in clients:
            c = TestClient(app)
            r = c.post("/api/login", json={"username": username, "password": PASSWORD})
            assert r.status_code == 200, r.text
            clients[username] = c
        return clients[username]
    return _login


def sample_bytes(name: str) -> bytes:
    return (SAMPLES / name).read_bytes()
