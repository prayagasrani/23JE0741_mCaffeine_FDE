"""Supabase Auth mode, tested against a fake Supabase Auth server (httpx MockTransport),
so it runs offline. The fake follows the real endpoints and response shapes and
issues real HS256-signed JWTs, so token verification is exercised for real too.
"""
import time
import uuid

import httpx
import jwt
import pytest

FAKE_URL = "https://fake-project.supabase.co"
JWT_SECRET = "fake-jwt-secret-for-tests-only-0123456789"
PASSWORD = "supabase-test-password"


class FakeSupabaseAuth:
    def __init__(self):
        self.users: dict[str, dict] = {}  # email -> {id, password}
        self.calls: list[str] = []

    def token_for(self, uid, email, exp_in=3600, secret=JWT_SECRET):
        now = int(time.time())
        return jwt.encode({"sub": uid, "email": email, "aud": "authenticated", "role": "authenticated",
                           "iss": f"{FAKE_URL}/auth/v1", "iat": now, "exp": now + exp_in}, secret, "HS256")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/auth/v1/token" and request.url.params.get("grant_type") == "password":
            body = jsonload(request)
            u = self.users.get(body["email"].lower())
            if not u or u["password"] != body["password"]:
                return httpx.Response(400, json={"code": 400, "error_code": "invalid_credentials",
                                                 "msg": "Invalid login credentials"})
            return httpx.Response(200, json={"access_token": self.token_for(u["id"], body["email"]),
                                             "token_type": "bearer", "expires_in": 3600,
                                             "user": {"id": u["id"], "email": body["email"]}})
        if path == "/auth/v1/admin/users":
            assert request.headers["apikey"] == "fake-service-key"
            if request.method == "POST":
                body = jsonload(request)
                email = body["email"].lower()
                if email in self.users:
                    return httpx.Response(422, json={"code": 422, "error_code": "email_exists",
                                                     "msg": "A user with this email address has already been registered"})
                self.users[email] = {"id": str(uuid.uuid4()), "password": body["password"]}
                return httpx.Response(200, json={"id": self.users[email]["id"], "email": email})
            return httpx.Response(200, json={"users": [{"id": u["id"], "email": e} for e, u in self.users.items()]})
        return httpx.Response(404, json={"msg": "not found"})


def jsonload(request):
    import json
    return json.loads(request.content)


@pytest.fixture(scope="module")
def fake(app, anon):
    from app import supabase_auth
    from app.config import settings
    saved = {k: getattr(settings, k) for k in ("auth_provider", "supabase_url", "supabase_anon_key",
                                               "supabase_service_key", "supabase_jwt_secret")}
    old_client = supabase_auth.client
    server = FakeSupabaseAuth()
    supabase_auth.client = httpx.Client(transport=httpx.MockTransport(server))
    settings.auth_provider = "supabase"
    settings.supabase_url = FAKE_URL
    settings.supabase_anon_key = "fake-anon-key"
    settings.supabase_service_key = "fake-service-key"
    settings.supabase_jwt_secret = JWT_SECRET
    # A user who already exists in Supabase before seeding (seed must link, not fail).
    server.users["approver1@podesk.example.com"] = {"id": "pre-existing-approver-id", "password": PASSWORD}
    from app.seed import seed_users
    seed_users(PASSWORD)
    yield server
    for k, v in saved.items():
        setattr(settings, k, v)
    supabase_auth.client = old_client


def test_seed_creates_and_links_supabase_users(fake):
    from app.db import SessionLocal, User
    with SessionLocal() as db:
        users = {u.username: u for u in db.query(User).all()}
    assert set(fake.users) >= {f"{u}@podesk.example.com" for u in ("creator1", "creator2", "approver1", "lead1")}
    assert users["approver1"].auth_user_id == "pre-existing-approver-id"   # found, not duplicated
    assert all(users[u].auth_user_id == fake.users[users[u].email]["id"] for u in users)


def test_login_goes_through_supabase(fake, app):
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.post("/api/login", json={"username": "creator1", "password": PASSWORD})
    assert r.status_code == 200 and r.json()["access_token"]
    assert "POST /auth/v1/token" in fake.calls
    assert c.get("/api/me").json()["username"] == "creator1"          # cookie session works
    # email works as the identifier too
    assert TestClient(app).post("/api/login", json={"email": "lead1@podesk.example.com",
                                                    "password": PASSWORD}).status_code == 200


def test_wrong_password_rejected_by_supabase(fake, app):
    from fastapi.testclient import TestClient
    r = TestClient(app).post("/api/login", json={"username": "creator1", "password": "wrong"})
    assert r.status_code == 401


def test_web_login_form_uses_supabase(fake, app):
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.post("/login", data={"username": "approver1", "password": PASSWORD, "next": "/pos"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pos"
    assert c.get("/pos").status_code == 200


def test_bearer_token_works_for_api_callers(fake, app):
    from fastapi.testclient import TestClient
    token = TestClient(app).post("/api/login", json={"username": "creator2", "password": PASSWORD}).json()["access_token"]
    c = TestClient(app)  # no cookie, token only
    r = c.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["username"] == "creator2"
    # Server-side rules still apply to token callers: creator2 can't approve.
    assert c.post("/api/pos/1/approve", headers={"Authorization": f"Bearer {token}"}).status_code == 403


@pytest.mark.parametrize("make_token", [
    lambda f: "not-a-jwt",
    lambda f: f.token_for(f.users["creator1@podesk.example.com"]["id"], "x", secret="attacker-secret-0123456789abcdef"),
    lambda f: f.token_for(f.users["creator1@podesk.example.com"]["id"], "x", exp_in=-10),   # expired
])
def test_forged_or_expired_tokens_are_401(fake, app, make_token):
    from fastapi.testclient import TestClient
    r = TestClient(app).get("/api/me", headers={"Authorization": f"Bearer {make_token(fake)}"})
    assert r.status_code == 401


def test_supabase_account_without_a_role_gets_no_access(fake, app):
    """Someone signs up directly on Supabase: valid password, but no row/roles here."""
    from fastapi.testclient import TestClient
    fake.users["stranger@gmail.com"] = {"id": "stranger-id", "password": "whatever-123"}
    r = TestClient(app).post("/api/login", json={"email": "stranger@gmail.com", "password": "whatever-123"})
    assert r.status_code == 403
    token = fake.token_for("stranger-id", "stranger@gmail.com")
    assert TestClient(app).get("/api/pos", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_supabase_down_gives_friendly_503(fake, app):
    from fastapi.testclient import TestClient
    from app import supabase_auth

    def down(request):
        raise httpx.ConnectError("connection refused")
    saved = supabase_auth.client
    supabase_auth.client = httpx.Client(transport=httpx.MockTransport(down))
    try:
        r = TestClient(app).post("/login", data={"username": "creator1", "password": PASSWORD})
        assert r.status_code == 503 and "not reachable" in r.text and "Traceback" not in r.text
    finally:
        supabase_auth.client = saved
