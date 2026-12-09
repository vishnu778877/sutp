"""HTTP API tests: auth, RBAC, tenant isolation, review->edit->auto-post via PATCH, secrets never leaked."""
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.fields import LoadStatus as S
from app.api import deps
from .helpers import *  # noqa

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_limits():
    deps._hits.clear()


def register(email="a@acme.example.com", org="Acme"):
    r = client.post("/api/auth/register", json={"email": email, "password": "correct-horse-battery", "full_name": "A", "organization_name": org})
    assert r.status_code == 200, r.text
    d = r.json()
    return {"Authorization": f"Bearer {d['access_token']}"}, d


def test_auth_flow_and_rbac():
    h, d = register()
    assert client.get("/api/auth/me", headers=h).json()["user"]["role"] == "owner"
    assert client.get("/api/loads").status_code == 401
    assert client.post("/api/auth/login", json={"email": "a@acme.example.com", "password": "wrong-password!!"}).status_code == 401
    r = client.post("/api/users", headers=h, json={"email": "v@acme.example.com", "password": "correct-horse-battery", "role": "viewer"})
    assert r.status_code == 200
    vh = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "v@acme.example.com", "password": "correct-horse-battery"}).json()["access_token"]}
    assert client.put("/api/rules", headers=vh, json={"auto_posting_enabled": False}).status_code == 403
    assert client.get("/api/rules", headers=vh).status_code == 200
    assert client.post("/api/auth/logout", headers=vh).json() == {"ok": True}
    assert client.get("/api/auth/me", headers=vh).status_code == 401  # session revoked


def _login(email="a@acme.example.com"):
    r = client.post("/api/auth/login", json={"email": email, "password": "correct-horse-battery"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_sign_in_lasts_until_sign_out_and_renews_itself():
    from app.config import get_settings
    from app.security import decode_token
    h, _ = register()
    d = decode_token(h["Authorization"].split()[1])
    assert d["exp"] - d["iat"] >= 90 * 24 * 3600  # not a 12-hour sign-in any more
    r = client.post("/api/auth/refresh", headers=h)
    assert r.status_code == 200
    h2 = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert decode_token(h2["Authorization"].split()[1])["sid"] == d["sid"]  # same session, new expiry
    assert client.get("/api/auth/me", headers=h2).status_code == 200
    client.post("/api/auth/logout", headers=h2)
    assert client.post("/api/auth/refresh", headers=h).status_code == 401  # a signed-out session cannot be renewed


def test_signing_out_in_one_browser_keeps_the_others_signed_in():
    register()
    laptop, phone = _login(), _login()
    assert client.post("/api/auth/logout", headers=laptop).json() == {"ok": True}
    assert client.get("/api/auth/me", headers=laptop).status_code == 401
    assert client.get("/api/auth/me", headers=phone).status_code == 200
    third = _login()
    client.post("/api/auth/logout", headers=third, json={"everywhere": True})
    assert client.get("/api/auth/me", headers=phone).status_code == 401


def test_register_rejects_weak_password():
    r = client.post("/api/auth/register", json={"email": "x@y.example.com", "password": "short", "organization_name": "X"})
    assert r.status_code == 422


def test_llm_keys_are_masked_and_no_default_provider():
    h, _ = register()
    assert client.get("/api/llm/configs", headers=h).json() == []  # nothing preselected
    r = client.post("/api/llm/configs", headers=h, json={"label": "G", "provider": "gemini", "model": "gemini-x", "api_key": "AIzaSECRETKEY1234"})
    assert r.status_code == 200 and "SECRET" not in r.text and r.json()["api_key_masked"].endswith("1234")
    assert client.post("/api/llm/configs", headers=h, json={"label": "x", "provider": "bogus", "model": "m", "api_key": "k"}).status_code == 422
    assert "SECRET" not in client.get("/api/llm/configs", headers=h).text


def test_truckstop_secrets_write_only():
    h, _ = register()
    client.put("/api/truckstop/credentials", headers=h, json={"environment": "integration", "client_id": "CID12345", "client_secret": "CSECRET",
                                                               "username": "u@x.example.com", "password": "PW-SECRET"})
    body = client.get("/api/truckstop/status", headers=h).text
    assert "CSECRET" not in body and "PW-SECRET" not in body and "CID12345" not in body
    assert client.get("/api/truckstop/status", headers=h).json()["configured"] is True


def test_review_edit_auto_post_via_api_and_tenant_isolation(mock_ts):
    h, d = register()
    import uuid
    from app.db import session_scope
    from app.models import ConnectedEmailAccount
    org_id = uuid.UUID(d["organization"]["id"])
    with session_scope() as db:
        a = ConnectedEmailAccount(org_id=org_id, email="o@acme.example.com", refresh_token_enc="x")
        db.add(a)
        db.flush()
        ids = {"org_id": org_id, "account_id": a.id}
    body = body_for_complete()
    f = complete_fields(body)
    del f["weight"]
    (lid,) = run_pipeline(ids, add_message(ids, body), FakeLLM(extraction={"loads": [{"fields": f}]}))
    r = client.get(f"/api/loads?statuses={S.NEEDS_HUMAN_REVIEW}", headers=h).json()
    assert r["total"] == 1 and r["items"][0]["origin"] == "Dallas, TX"
    det = client.get(f"/api/loads/{lid}", headers=h).json()
    assert any(i["field"] == "weight" for i in det["issues"]) and "edit" in det["allowed_actions"]
    assert client.patch(f"/api/loads/{lid}/fields", headers=h, json={"fields": {"weight": "lots"}}).status_code == 422
    out = client.patch(f"/api/loads/{lid}/fields", headers=h, json={"fields": {"weight": "40000"}}).json()
    assert out["load"]["status"] == S.POSTED_SUCCESSFULLY and out["load"]["truckstop_load_id"]
    assert out["field_meta"]["weight"]["source"].startswith("user_edit")
    # posted: an edit is sent to Truckstop as an update of the same posting
    assert "update_on_truckstop" in out["allowed_actions"]
    guid = out["load"]["truckstop_load_id"]
    upd = client.patch(f"/api/loads/{lid}/fields", headers=h, json={"fields": {"weight": "42000", "rate": "2500"}})
    assert upd.status_code == 200, upd.text
    assert upd.json()["load"]["status"] == S.POSTED_SUCCESSFULLY and upd.json()["load"]["truckstop_load_id"] == guid
    (g, sent), = mock_ts.updates
    assert g == guid and sent["Dimensional"]["weight"] == 42000 and sent["rateAttributes"]["postedAllInRate"]["amount"] == 2500
    assert any("updated on Truckstop" in a["message"] for a in upd.json()["activity"])
    # an edit that would make the load invalid is refused and changes nothing, here or on Truckstop
    bad = client.patch(f"/api/loads/{lid}/fields", headers=h, json={"fields": {"pickup_city": None}})
    assert bad.status_code == 422 and len(mock_ts.updates) == 1
    assert client.get(f"/api/loads/{lid}", headers=h).json()["fields"]["pickup_city"] == "Dallas"
    # another org can neither see nor touch it
    h2, _ = register("b@other.example.com", "Other")
    assert client.get(f"/api/loads/{lid}", headers=h2).status_code == 404
    assert client.get("/api/loads", headers=h2).json()["total"] == 0
    s = client.get("/api/dashboard/summary", headers=h).json()
    assert s["kpis"]["successfully_posted"] == 1 and s["posting_success_rate"] == 1.0
    assert client.get("/api/activity", headers=h).json()["total"] > 3
    # booked / cancelled: delete from Truckstop with Truckstop's numeric reason code
    assert client.post(f"/api/loads/{lid}/truckstop/delete", headers=h, json={"reason": "Booked?"}).status_code == 422
    gone = client.post(f"/api/loads/{lid}/truckstop/delete", headers=h, json={"reason": "2", "comment": "customer cancelled"})
    assert gone.status_code == 200 and gone.json()["load"]["status"] == S.IGNORED
    assert mock_ts.deleted == [guid] and mock_ts.delete_reasons == ["2"]
    assert any("Cancelled: customer cancelled" in a["message"] for a in gone.json()["activity"])
