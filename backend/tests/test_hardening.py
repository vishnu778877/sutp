"""Regression tests for issues found in the pre-migration audit."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request
from app.api import deps
from app.config import Settings
from app.db import session_scope
from app.fields import LoadStatus as S
from app.main import app
from app.models import BackgroundJob, ConnectedEmailAccount, Load, Organization, TruckstopPostedLoad, utcnow
from app.services import orchestrator as orch
from app.services.gmail import client as gclient
from app.services.gmail.oauth_config import OAuthCreds
from app.services.truckstop.mapping import truckstop_load_number
from app.timeutil import business_date
from .helpers import *  # noqa


def _posted_load(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    return lid


def _four_digit(org):
    from app.models import TruckstopIntegration
    from app.services.truckstop import service as ts_service
    with session_scope() as db:
        integ = ts_service.get_integration(db, org["org_id"])
        if integ is None:
            integ = TruckstopIntegration(org_id=org["org_id"], mapping_config={})
            db.add(integ)
        integ.mapping_config = {**(integ.mapping_config or {}), "load_number_style": "four_digit"}


def test_four_digit_load_numbers():
    cfg = {"load_number_style": "four_digit"}
    assert truckstop_load_number("b4b4a926-0000", "LD-002318", cfg) == "2318"
    assert truckstop_load_number("b4b4a926-0000", "LD-000007", cfg) == "0007"
    assert truckstop_load_number("b4b4a926-0000", "LD-012345", cfg) == "2345"  # repeats after 9999
    assert truckstop_load_number("b4b4a926-0000", "LD-002318") == "B4B4-LD-002318"  # default unchanged


def test_series_load_numbers():
    assert truckstop_load_number("b4b4a926-0000", "LD-002318", {}, series=1) == "1318"
    assert truckstop_load_number("b4b4a926-0000", "LD-000007", {"load_number_style": "four_digit"}, series=2) == "2007"
    assert truckstop_load_number("b4b4a926-0000", "LD-001000", {}, series=1) == "1000"
    assert truckstop_load_number("b4b4a926-0000", "LD-000005", {"load_number_style": "prefixed"}, series=1) == "B4B4-LD-000005"


def test_each_organization_posts_its_own_series(org, mock_ts):
    with session_scope() as db:
        db.get(Organization, org["org_id"]).load_series = 3
    lid = _posted_load(org, mock_ts)
    assert next(iter(mock_ts.loads.values()))["loadNumber"] == "3001"
    from app.api.loads import items_for
    with session_scope() as db:
        assert items_for(db, [db.get(Load, lid)])[0]["truckstop_number"] == "3001"


def test_four_digit_number_is_posted_shown_and_reconciled(org, mock_ts):
    _four_digit(org)
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("timeout_created")  # created on Truckstop, but we never saw the answer
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.RETRY_PENDING
    assert orch.post_load(org["org_id"], lid) == S.POSTED_SUCCESSFULLY  # found by its four-digit number
    assert mock_ts.create_calls == 1
    sent = next(iter(mock_ts.loads.values()))
    assert sent["loadNumber"] == "0001"
    from app.api.loads import items_for
    with session_scope() as db:
        assert items_for(db, [db.get(Load, lid)])[0]["truckstop_number"] == "0001"


# ---- reconcile failure must not become a tight retry loop ----
def test_reconcile_failure_parks_the_load_until_its_retry_time(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("server_error")  # uncertain create
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    mock_ts.search_fail = True
    # the user (or a rule change) pushes it back to READY_TO_POST while the last attempt is still UNCERTAIN
    assert orch.revalidate_and_post(org["org_id"], lid) == "UNKNOWN"
    with session_scope() as db:
        db.execute(BackgroundJob.__table__.delete())  # earlier delayed retry jobs would also (correctly) block re-queueing
    with session_scope() as db:
        load = db.get(Load, lid)
        assert load.status == S.READY_TO_POST and load.next_retry_at > utcnow() + timedelta(minutes=4)
        assert orch.sweep_ready_loads(db) == 0  # not re-queued every scheduler tick
    assert mock_ts.create_calls == 1
    with session_scope() as db:  # once the wait is over it is picked up again
        db.get(Load, lid).next_retry_at = utcnow() - timedelta(seconds=1)
    with session_scope() as db:
        assert orch.sweep_ready_loads(db) == 1


def test_update_sends_back_truckstop_stop_ids():
    payload = {"loadNumber": "X", "loadStops": [{"type": 1, "sequence": 1, "location": {"city": "A"}},
                                                {"type": 2, "sequence": 2, "location": {"city": "B"}}]}
    current = {"loadStops": [{"id": "s2", "type": 2, "sequence": 2}, {"id": "s1", "type": 1, "sequence": 1}]}
    body = orch._with_stop_ids(payload, current)
    assert [s.get("id") for s in body["loadStops"]] == ["s1", "s2"] and "id" not in payload["loadStops"][0]
    assert orch._with_stop_ids(payload, None)["loadStops"] == payload["loadStops"]


# ---- posting again after "delete from Truckstop" ----
def test_repost_after_delete_revives_the_posted_record(org, mock_ts):
    lid = _posted_load(org, mock_ts)
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        first_guid = orch.posted_guid(db, org["org_id"], lid)
    orch.delete_posted(org["org_id"], lid, "Load covered", "comment", "tester")  # old word reasons still map to a code
    assert mock_ts.delete_reasons == ["0"]
    assert status_of(lid) == S.IGNORED
    assert orch.revalidate_and_post(org["org_id"], lid, actor="tester") == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        rows = list(db.scalars(select(TruckstopPostedLoad)))
        assert len(rows) == 1 and rows[0].deleted_at is None
        assert orch.posted_guid(db, org["org_id"], lid) == rows[0].truckstop_load_id != first_guid  # points at the NEW posting


# ---- load numbers sent to Truckstop are unique across organizations ----
def test_load_numbers_are_prefixed_per_organization(org, mock_ts):
    lid = _posted_load(org, mock_ts)
    with session_scope() as db:
        internal = db.get(Load, lid).internal_load_id
    sent = next(iter(mock_ts.loads.values()))
    assert sent["loadNumber"] == truckstop_load_number(org["org_id"], internal) != internal
    other = Organization(name="Other")
    with session_scope() as db:
        db.add(other)
        db.flush()
        other_id = other.id
    assert truckstop_load_number(other_id, internal) != truckstop_load_number(org["org_id"], internal)  # both orgs have LD-000001


# ---- business time zone ----
def test_dates_use_the_business_timezone_not_utc():
    late_evening_eastern = datetime(2026, 3, 6, 1, 30, tzinfo=timezone.utc)  # 8:30pm on Mar 5 in New York
    assert business_date(late_evening_eastern).isoformat() == "2026-03-05"
    assert business_date(datetime(2026, 3, 6, 1, 30)).isoformat() == "2026-03-05"  # naive is taken as UTC


def test_invalid_timezone_and_weak_production_secret_are_rejected():
    with pytest.raises(ValueError, match="BUSINESS_TIMEZONE"):
        Settings(_env_file=None, business_timezone="Mars/Olympus")
    for weak in ("dev-only-change-me", "change-me-long-random", "short"):
        with pytest.raises(ValueError, match="JWT_SECRET"):
            Settings(_env_file=None, environment="production", master_key="k", jwt_secret=weak)
    Settings(_env_file=None, environment="production", master_key="k", jwt_secret="x" * 40)  # fine
    Settings(_env_file=None, environment="development")  # dev keeps working without setup


# ---- rate limiting sees real clients behind the frontend proxy ----
def _req(peer, xff=None):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234), "method": "GET", "path": "/"})


def test_client_ip_trusts_forwarded_for_only_from_a_local_proxy():
    assert deps.client_ip(_req("127.0.0.1", "203.0.113.9, 10.0.0.2")) == "203.0.113.9"
    assert deps.client_ip(_req("172.18.0.5", "198.51.100.7")) == "198.51.100.7"      # docker network hop
    assert deps.client_ip(_req("8.8.8.8", "1.2.3.4")) == "8.8.8.8"                  # public peer: header is spoofable
    assert deps.client_ip(_req("127.0.0.1")) == "127.0.0.1"


# ---- sign-up policy switches (off by default) ----
def _register(c, email):
    return c.post("/api/auth/register", json={"email": email, "password": "correct-horse-battery", "organization_name": "X"})


def test_password_signup_can_be_closed_after_the_first_account(monkeypatch):
    from app.config import get_settings
    deps._hits.clear()
    c = TestClient(app)
    assert _register(c, "first@acme.example.com").status_code == 200           # bootstrap account always allowed
    monkeypatch.setattr(get_settings(), "allow_password_signup", False)
    r = _register(c, "victim@gmail.com")                                        # cannot pre-register someone else's address
    assert r.status_code == 403 and "Google" in r.json()["detail"]
    assert c.get("/api/auth/providers").json()["password_signup"] is False
    with session_scope() as db:
        from app.models import User
        assert [u.email for u in db.scalars(select(User))] == ["first@acme.example.com"]


def test_allowed_email_domains_limit_new_accounts_for_password_and_google(monkeypatch):
    from app.config import email_domain_allowed, get_settings
    s = get_settings()
    assert email_domain_allowed("anyone@anywhere.com")                          # empty list = no restriction
    monkeypatch.setattr(s, "allowed_email_domains", " Acme.com , @partner.org ")
    assert email_domain_allowed("a@acme.com") and email_domain_allowed("b@PARTNER.org") and not email_domain_allowed("c@gmail.com")
    deps._hits.clear()
    c = TestClient(app)
    assert _register(c, "boss@acme.com").status_code == 200                     # first account is the bootstrap owner
    assert _register(c, "x@gmail.com").status_code == 403
    assert _register(c, "ok@partner.org").status_code == 200
    # Google: a new user from a non-approved domain is refused, an approved one is created
    from app.services.google_login import LoginError, complete_login
    import base64, json as _json

    def tok(email):
        body = base64.urlsafe_b64encode(_json.dumps({"email": email, "email_verified": True, "name": "N"}).encode()).decode().rstrip("=")
        return {"id_token": f"h.{body}.s", "access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": "s"}
    with session_scope() as db:
        with pytest.raises(LoginError, match="domain"):
            complete_login(db, tok("stranger@gmail.com"))
    with session_scope() as db:
        assert complete_login(db, tok("new@acme.com"))


# ---- Gmail connect flow is bound to the browser that started it ----
CREDS = OAuthCreds("cid.apps.googleusercontent.com", "secret", "http://localhost:3000/api/gmail/oauth/callback", "env")


def test_gmail_connect_requires_the_binding_cookie(monkeypatch):
    deps._hits.clear()
    monkeypatch.setattr("app.services.gmail.oauth_config.env_creds", lambda: CREDS)
    monkeypatch.setattr(gclient, "exchange_code", lambda code, http=None, creds=None: {
        "access_token": "at", "refresh_token": "rt", "expires_in": 3600, "scope": "gmail.readonly",
        "id_token": "h." + __import__("base64").urlsafe_b64encode(b'{"email":"me@gmail.com"}').decode().rstrip("=") + ".s"})
    owner = TestClient(app)
    r = owner.post("/api/auth/register", json={"email": "o@acme.example.com", "password": "correct-horse-battery", "organization_name": "Acme"})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    url = owner.post("/api/gmail/connect", headers=h).json()["authorization_url"]
    state = parse_qs(urlparse(url).query)["state"][0]
    assert owner.cookies.get("g_connect_bind")
    attacker_link = TestClient(app).get("/api/gmail/oauth/callback", params={"code": "c", "state": state}, follow_redirects=False)  # victim's browser, no cookie
    assert "error=" in attacker_link.headers["location"] and "connected=1" not in attacker_link.headers["location"]
    with session_scope() as db:
        assert db.scalar(select(ConnectedEmailAccount.id)) is None
    ok = owner.get("/api/gmail/oauth/callback", params={"code": "c", "state": state}, follow_redirects=False)
    assert "connected=1" in ok.headers["location"]
    with session_scope() as db:
        assert db.scalar(select(ConnectedEmailAccount.email)) == "me@gmail.com"


def test_secret_comparison_cannot_crash_on_non_ascii_or_empty_values():
    from app.api.integrations import _same_secret
    assert _same_secret("abc", "abc") is True
    assert _same_secret("café", "abc") is False  # compare_digest on str raises TypeError for non-ASCII; this must not
    assert _same_secret("", "") is False and _same_secret(None, "x") is False
