"""One company, several people: roles, each person's mailbox / loads / number series, posting held per person, the
platform owner's settings and "Log in as"."""
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api import deps
from app.db import session_scope
from app.fields import LoadStatus as S
from app.main import app
from app.models import ActivityLog, ConnectedEmailAccount, Load, OrganizationMember, User, UserSession
from .helpers import *  # noqa

client = TestClient(app)
PW = "correct-horse-battery"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _company():
    """Platform owner (registers first) + Chris (admin, series 1) + Ben (user, series 2, posting held)."""
    deps._hits.clear()
    r = client.post("/api/auth/register", json={"email": "owner@platform.example.com", "password": PW, "organization_name": "Co"})
    assert r.status_code == 200, r.text
    oh = _h(r.json()["access_token"])
    org_id = r.json()["organization"]["id"]
    with session_scope() as db:  # the platform owner reads no mailbox and has no series of their own
        db.scalar(select(OrganizationMember).where(OrganizationMember.org_id == org_id)).load_series = None
    chris = client.post("/api/users", headers=oh, json={"email": "chris@co.example.com", "password": PW, "role": "admin",
                                                        "auto_post": True}).json()
    ben = client.post("/api/users", headers=oh, json={"email": "ben@co.example.com", "password": PW, "role": "member"}).json()
    assert (chris["series"], ben["series"], ben["auto_post"]) == (1, 2, False)
    login = lambda e: _h(client.post("/api/auth/login", json={"email": e, "password": PW}).json()["access_token"])
    with session_scope() as db:  # each person's mailbox
        for p in (chris, ben):
            a = ConnectedEmailAccount(org_id=org_id, user_id=p["id"], email=p["email"], refresh_token_enc="x")
            db.add(a)
            db.flush()
            p["account_id"] = a.id
    return {"org_id": org_id, "owner": oh, "chris": chris, "ben": ben, "ch": login("chris@co.example.com"), "bh": login("ben@co.example.com")}


def _load_from(c, person, ref, mid, days=5):
    ids = {"org_id": c["org_id"], "account_id": person["account_id"]}
    body = body_for_complete().replace(future(), future(days))
    f = complete_fields(body)
    f["pickup_date"] = [cand(future(days), future(days))]
    f["customer_load_reference"] = [cand(ref)]
    msg = add_message(ids, body, mid=mid, thread=mid)
    (lid,) = run_pipeline(ids, msg, FakeLLM(extraction={"loads": [{"fields": f}]}))
    return lid


def test_roles_platform_settings_are_owner_only(mock_ts):
    c = _company()
    creds = {"environment": "integration", "client_id": "c", "client_secret": "s", "username": "u", "password": "p"}
    assert client.put("/api/truckstop/credentials", headers=c["ch"], json=creds).status_code == 403  # lead
    assert client.post("/api/llm/configs", headers=c["ch"], json={"provider": "gemini", "model": "m", "api_key": "k"}).status_code == 403
    assert client.put("/api/truckstop/credentials", headers=c["owner"], json=creds).status_code != 403
    # leads set up customers; users only work loads
    cust = {"name": "Acme", "email_domains": ["acme.test"]}
    assert client.post("/api/customers", headers=c["bh"], json=cust).status_code == 403
    assert client.post("/api/customers", headers=c["ch"], json=cust).status_code == 200
    # nobody can hand out the platform owner role
    assert client.patch(f"/api/users/{c['ben']['id']}", headers=c["owner"], json={"role": "owner"}).status_code == 422


def test_each_person_gets_their_own_loads_and_numbers(mock_ts):
    c = _company()
    client.patch(f"/api/users/{c['ben']['id']}", headers=c["ch"], json={"auto_post": True})
    a = _load_from(c, c["chris"], "REF-A", "m1")
    b = _load_from(c, c["ben"], "REF-B", "m2", days=7)  # another load (same lane and day would be a duplicate)
    sent = {v["loadNumber"] for v in mock_ts.loads.values()}
    assert (status_of(a), status_of(b)) == (S.POSTED_SUCCESSFULLY, S.POSTED_SUCCESSFULLY)
    assert sent == {"1001", "2001"}  # Chris's series 1, Ben's series 2
    with session_scope() as db:
        assert (str(db.get(Load, a).owner_user_id), str(db.get(Load, b).owner_user_id)) == (c["chris"]["id"], c["ben"]["id"])
    mine = client.get("/api/loads", headers=c["bh"]).json()["items"]
    assert [x["id"] for x in mine] == [str(b)] and mine[0]["truckstop_number"] == "2001" and mine[0]["owner"]
    assert client.get(f"/api/loads/{a}", headers=c["bh"]).status_code == 404  # a user cannot open someone else's load
    assert client.get("/api/loads", headers=c["ch"]).json()["total"] == 2  # a lead sees everyone's
    assert client.get("/api/loads", headers=c["ch"], params={"owner": c["ben"]["id"]}).json()["total"] == 1
    detail = client.get(f"/api/loads/{b}", headers=c["ch"]).json()
    assert detail["mailbox"]["email"] == "ben@co.example.com"
    assert client.get("/api/dashboard/summary", headers=c["bh"]).json()["kpis"]["loads_extracted"] == 1


def test_a_new_persons_posting_is_held_until_an_admin_turns_it_on(mock_ts):
    c = _company()
    b = _load_from(c, c["ben"], "REF-B", "m2")
    assert status_of(b) == S.READY_TO_POST and not mock_ts.loads  # held: read, checked, not posted
    assert client.patch(f"/api/users/{c['ben']['id']}", headers=c["bh"], json={"auto_post": True}).status_code == 403
    r = client.patch(f"/api/users/{c['ben']['id']}", headers=c["ch"], json={"auto_post": True})
    assert r.status_code == 200 and r.json()["auto_post"] is True
    from app.services import orchestrator as orch
    orch.post_load(c["org_id"], b)
    assert status_of(b) == S.POSTED_SUCCESSFULLY


def test_login_as_is_owner_only_and_recorded(mock_ts):
    c = _company()
    assert client.post(f"/api/users/{c['ben']['id']}/login-as", headers=c["ch"]).status_code == 403
    r = client.post(f"/api/users/{c['ben']['id']}/login-as", headers=c["owner"])
    assert r.status_code == 200
    ih = _h(r.json()["access_token"])
    me = client.get("/api/auth/me", headers=ih).json()
    assert me["user"]["email"] == "ben@co.example.com" and me["impersonator"]["email"] == "owner@platform.example.com"
    b = _load_from(c, c["ben"], "REF-B", "m2")  # held: READY_TO_POST
    assert client.patch(f"/api/loads/{b}/fields", headers=ih, json={"fields": {"commodity": "Steel coils"}}).status_code == 200
    with session_scope() as db:
        actors = set(db.scalars(select(ActivityLog.actor).where(ActivityLog.entity_id == str(b))))
    assert "owner@platform.example.com (as ben@co.example.com)" in actors
    # leaving ends only that session; Ben stays signed in
    assert client.post("/api/auth/logout", headers=ih, json={"everywhere": True}).status_code == 200
    assert client.get("/api/auth/me", headers=ih).status_code == 401
    assert client.get("/api/auth/me", headers=c["bh"]).status_code == 200
    with session_scope() as db:
        assert db.scalar(select(ActivityLog).where(ActivityLog.action == "login_as")) is not None


def test_google_sign_in_of_a_new_person_joins_the_company_held(monkeypatch):
    from app.services import google_login
    from app.services.gmail import client as gclient
    c = _company()
    monkeypatch.setattr(gclient, "id_token_claims", lambda t: {"email": "new@co.example.com", "email_verified": True, "name": "New"})
    monkeypatch.setattr(google_login.gmail, "connect_account", lambda *a, **k: None)
    with session_scope() as db:
        google_login.complete_login(db, {"id_token": "x", "access_token": "a"})
    with session_scope() as db:
        u = db.scalar(select(User).where(User.email == "new@co.example.com"))
        m = db.scalar(select(OrganizationMember).where(OrganizationMember.user_id == u.id))
        assert str(m.org_id) == c["org_id"] and m.role == "member" and m.load_series == 3 and m.auto_post is False


def test_agent_codes_give_four_digit_numbers(mock_ts):
    """Two-digit agent codes (Ben 11, Chris 22 ...): code + three digits of the person's counter (22001, 22002 ...)."""
    from app.services.truckstop.mapping import series_number
    assert (series_number(22, 1), series_number(22, 2355), series_number(1, 7), series_number(11, 100)) == ("22001", "22355", "1007", "11100")
    c = _company()
    assert client.patch(f"/api/users/{c['chris']['id']}", headers=c["ch"], json={"series": 22}).status_code == 200
    r = client.patch(f"/api/users/{c['ben']['id']}", headers=c["ch"], json={"series": 22, "auto_post": True})
    assert r.status_code == 409 and "chris@co.example.com" in r.json()["detail"]  # a code belongs to one person
    assert client.patch(f"/api/users/{c['ben']['id']}", headers=c["ch"], json={"series": 100}).status_code == 422
    assert client.patch(f"/api/users/{c['ben']['id']}", headers=c["ch"], json={"series": 11}).json()["series"] == 11
    a = _load_from(c, c["chris"], "REF-A", "m1")
    assert status_of(a) == S.POSTED_SUCCESSFULLY
    assert {v["loadNumber"] for v in mock_ts.loads.values()} == {"22001"}
    # the next new person gets the next free code in the pattern
    assert client.post("/api/users", headers=c["owner"], json={"email": "kent@co.example.com", "role": "member"}).json()["series"] == 33


def test_a_live_load_keeps_the_number_it_was_posted_with(mock_ts):
    from app.models import TruckstopPostedLoad
    from app.services.truckstop.numbers import load_number
    c = _company()
    client.patch(f"/api/users/{c['chris']['id']}", headers=c["ch"], json={"series": 22})
    a = _load_from(c, c["chris"], "REF-A", "m1")
    with session_scope() as db:
        row = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == a))
        assert row.payload["loadNumber"] == "22001"
        row.payload = {**row.payload, "loadNumber": "2201"}  # posted under the old four-digit format
    with session_scope() as db:
        assert load_number(db, db.get(Load, a)) == "2201"  # a rate update or search keeps using it


def test_any_agent_can_look_up_anyones_load_but_only_what_a_carrier_may_hear(mock_ts):
    c = _company()
    a = _load_from(c, c["chris"], "REF123", "m1")  # Chris's load; Ben takes the carrier's call
    assert status_of(a) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        city = db.get(Load, a).stops[0].city
    for q in ("1001", "ref12", city[:5]):
        items = client.get("/api/loads/lookup", headers=c["bh"], params={"q": q}).json()["items"]
        assert len(items) == 1, q
        (it,) = items
        assert it["truckstop_number"] == "1001" and it["on_truckstop"] and not it["mine"] and it["owner"]
        assert it["id"] is None  # Ben cannot open (or edit) Chris's load, only read the card
        assert it["posted_rate"] is not None and it["origin"] and it["pickup_date"]
        assert not {"customer_rate", "rate", "sender", "email_subject", "email"} & set(it)  # never the customer side
    assert client.get("/api/loads/lookup", headers=c["bh"], params={"q": "1"}).json()["items"] == []  # 2+ characters
    assert client.get("/api/loads/lookup", headers=c["ch"], params={"q": "1001"}).json()["items"][0]["id"] == str(a)
    with session_scope() as db:  # ignored loads are not offered
        db.get(Load, a).status = S.IGNORED
    assert client.get("/api/loads/lookup", headers=c["bh"], params={"q": "1001"}).json()["items"] == []
