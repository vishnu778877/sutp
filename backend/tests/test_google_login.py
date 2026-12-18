"""'Continue with Google': provider discovery, state/cookie binding, user+org creation, Gmail connect, safety rules."""
import base64
import json
from urllib.parse import parse_qs, urlparse
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api import deps
from app.config import get_settings
from app.db import session_scope
from app.main import app
from app.models import ConnectedEmailAccount, OrganizationMember, User
from app.security import signed_state
from app.services.gmail import client as gclient
from app.services.gmail.oauth_config import OAuthCreds

CREDS = OAuthCreds("cid.apps.googleusercontent.com", "secret", "http://localhost:3000/api/gmail/oauth/callback", "env")


@pytest.fixture(autouse=True)
def _google(monkeypatch):
    deps._hits.clear()
    monkeypatch.setattr("app.api.auth.env_creds", lambda: CREDS)
    monkeypatch.setattr("app.api.integrations.env_creds", lambda: CREDS)


def _id_token(email, verified=True, name="Pat Broker"):
    body = base64.urlsafe_b64encode(json.dumps({"email": email, "email_verified": verified, "name": name}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


def _fake_exchange(email, verified=True, refresh="rt-1"):
    def f(code, http=None, creds=None):
        tok = {"access_token": "at", "expires_in": 3600, "scope": "openid https://www.googleapis.com/auth/gmail.readonly", "id_token": _id_token(email, verified)}
        if refresh:
            tok["refresh_token"] = refresh
        return tok
    return f


def _start(client):
    r = client.get("/api/auth/google/start", follow_redirects=False)
    assert r.status_code in (302, 307), r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    return q, client.cookies.get("g_login_bind")


def test_providers_and_start_url():
    c = TestClient(app)
    assert c.get("/api/auth/providers").json() == {"password": True, "google": True, "password_signup": True}
    q, bind = _start(c)
    assert bind
    assert q["client_id"] == [CREDS.client_id] and q["access_type"] == ["offline"]
    assert "https://www.googleapis.com/auth/gmail.readonly" in q["scope"][0] and "openid" in q["scope"][0]


def test_not_configured(monkeypatch):
    monkeypatch.setattr("app.api.auth.env_creds", lambda: None)
    c = TestClient(app)
    assert c.get("/api/auth/providers").json()["google"] is False
    assert c.get("/api/auth/google/start", follow_redirects=False).status_code == 503


def test_new_user_gets_org_gmail_and_session(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("pat@gmail.com"))
    c = TestClient(app)
    q, _ = _start(c)
    r = c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    loc = r.headers["location"]
    assert "/auth/callback#token=" in loc
    token = loc.split("#token=")[1]
    me = c.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["user"]["email"] == "pat@gmail.com" and me["user"]["role"] == "owner"
    with session_scope() as db:
        acct = db.scalar(select(ConnectedEmailAccount).where(ConnectedEmailAccount.email == "pat@gmail.com"))
        assert acct.status == "CONNECTED" and acct.provider == "gmail" and acct.refresh_token_enc


def test_returning_user_logs_in_without_duplicates(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("pat@gmail.com"))
    c = TestClient(app)
    for _ in range(2):
        q, _ = _start(c)
        r = c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
        assert "#token=" in r.headers["location"]
    with session_scope() as db:
        assert len(list(db.scalars(select(User)))) == 1
        assert len(list(db.scalars(select(ConnectedEmailAccount)))) == 1


def test_cookie_binding_blocks_login_csrf(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("pat@gmail.com"))
    attacker = TestClient(app)
    q, _ = _start(attacker)
    victim = TestClient(app)  # never visited /start, so no binding cookie
    r = victim.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"] and "#token=" not in r.headers["location"]
    with session_scope() as db:
        assert db.scalar(select(User.id)) is None


def test_unverified_email_rejected(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("pat@gmail.com", verified=False))
    c = TestClient(app)
    q, _ = _start(c)
    r = c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"]
    with session_scope() as db:
        assert db.scalar(select(User.id)) is None


def test_missing_refresh_token_rolls_back_signup(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("pat@gmail.com", refresh=None))
    c = TestClient(app)
    q, _ = _start(c)
    r = c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"]
    with session_scope() as db:
        assert db.scalar(select(User.id)) is None  # no half-created account


def test_signup_disabled_blocks_new_google_users(monkeypatch):
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("first@gmail.com"))
    c = TestClient(app)
    q, _ = _start(c)
    assert "#token=" in c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False).headers["location"]
    monkeypatch.setattr(get_settings(), "allow_signup", False)
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("second@gmail.com"))
    c2 = TestClient(app)
    q, _ = _start(c2)
    r = c2.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"]
    with session_scope() as db:
        assert len(list(db.scalars(select(User)))) == 1


def test_existing_member_does_not_swap_org_mailbox(monkeypatch):
    # an org that already uses shared@acme.test; its owner signs in with a personal Google account
    c0 = TestClient(app)
    reg = c0.post("/api/auth/register", json={"email": "owner@gmail.com", "password": "correct-horse-battery", "organization_name": "Acme"})
    assert reg.status_code == 200
    with session_scope() as db:
        org_id = db.scalar(select(OrganizationMember.org_id))
        db.add(ConnectedEmailAccount(org_id=org_id, email="shared@acme.test", refresh_token_enc="x", status="CONNECTED"))
    monkeypatch.setattr(gclient, "exchange_code", _fake_exchange("owner@gmail.com"))
    c = TestClient(app)
    q, _ = _start(c)
    assert "#token=" in c.get("/api/gmail/oauth/callback", params={"code": "c", "state": q["state"][0]}, follow_redirects=False).headers["location"]
    with session_scope() as db:
        accts = {a.email: a.status for a in db.scalars(select(ConnectedEmailAccount))}
        assert accts["shared@acme.test"] == "CONNECTED"  # never swapped out; the person's own mailbox is added beside it


def test_regular_gmail_connect_callback_still_works(monkeypatch):
    c = TestClient(app)
    r = c.get("/api/gmail/oauth/callback", params={"code": "c", "state": "garbage"}, follow_redirects=False)
    assert "/email-integration?error=invalid_state" in r.headers["location"]
