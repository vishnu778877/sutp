"""LLM_* / TRUCKSTOP_* env defaults: seeded only into organizations that have nothing, never overwriting UI settings."""
import pytest
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.api import deps
from app.config import get_settings
from app.db import session_scope
from app.main import app
from app.models import LLMConfiguration, Organization
from app.security import decrypt, encrypt
from app.services import env_defaults as ed
from app.services.truckstop import service as ts
from app.services.truckstop.mapping import merged_mapping


@pytest.fixture
def env(monkeypatch):
    s = get_settings()
    for k, v in dict(llm_provider="gemini", llm_model="gemini-2.5-flash", llm_api_key="AIza-ENV-KEY-1234", llm_base_url="",
                     truckstop_environment="integration", truckstop_client_id="cid-9891", truckstop_client_secret="csecret",
                     truckstop_username="broker@acme.example.com", truckstop_password="pw-secret",
                     truckstop_post_as_user_id="", truckstop_default_commodity_id=75,
                     truckstop_load_action_id="7", truckstop_load_action_option="PostOnly").items():
        monkeypatch.setattr(s, k, v)
    deps._hits.clear()
    return s


def _org(name="Acme"):
    with session_scope() as db:
        o = Organization(name=name)
        db.add(o)
        db.flush()
        return o.id


def test_seeds_empty_org(env):
    org_id = _org()
    with session_scope() as db:
        assert ed.seed_org_from_env(db, org_id) == ["llm", "truckstop"]
    with session_scope() as db:
        llm = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id))
        assert (llm.provider, llm.model, llm.is_active) == ("gemini", "gemini-2.5-flash", True)
        assert decrypt(llm.api_key_enc) == "AIza-ENV-KEY-1234" and llm.api_key_masked.endswith("1234")
        integ = ts.get_integration(db, org_id)
        assert ts.is_configured(integ) and integ.environment == "integration"
        assert decrypt(integ.password_enc) == "pw-secret" and integ.client_id_masked.endswith("9891")
        m = merged_mapping(integ.mapping_config)
        assert m["default_commodity_id"] == 75 and m["load_action"] == {"loadActionId": "7", "loadActionOption": "PostOnly"}


def test_idempotent(env):
    org_id = _org()
    with session_scope() as db:
        ed.seed_org_from_env(db, org_id)
    with session_scope() as db:
        assert ed.seed_org_from_env(db, org_id) == []
        assert len(list(db.scalars(select(LLMConfiguration)))) == 1


def test_ui_settings_are_never_overwritten(env):
    org_id = _org()
    with session_scope() as db:
        db.add(LLMConfiguration(org_id=org_id, label="mine", provider="openai", model="gpt-x", api_key_enc=encrypt("sk-mine"),
                                api_key_masked="****", is_active=False))  # even an inactive UI entry blocks seeding
        ts.save_credentials(db, org_id, environment="production", client_id="ui-cid", client_secret="ui-sec",
                            username="ui@x.example.com", password="ui-pw", post_as_user_id="GUID-1")
    with session_scope() as db:
        assert ed.seed_org_from_env(db, org_id) == []
    with session_scope() as db:
        assert [c.label for c in db.scalars(select(LLMConfiguration))] == ["mine"]
        integ = ts.get_integration(db, org_id)
        assert integ.environment == "production" and integ.post_as_user_id == "GUID-1" and decrypt(integ.client_id_enc) == "ui-cid"


def test_incomplete_or_invalid_env_is_ignored(env, monkeypatch):
    monkeypatch.setattr(env, "truckstop_password", "")           # incomplete Truckstop credentials
    monkeypatch.setattr(env, "llm_provider", "not-a-provider")   # unknown provider
    org_id = _org()
    with session_scope() as db:
        assert ed.seed_org_from_env(db, org_id) == []
    with session_scope() as db:
        assert db.scalar(select(LLMConfiguration.id)) is None and ts.get_integration(db, org_id) is None
    monkeypatch.setattr(env, "truckstop_password", "pw")
    monkeypatch.setattr(env, "truckstop_environment", "mock")    # mock can never come from env
    with session_scope() as db:
        assert ed.seed_org_from_env(db, org_id) == []


def test_nothing_set_is_a_noop():
    org_id = _org()
    with session_scope() as db:
        assert ed.seed_all_orgs(db) == {} and ed.seed_org_from_env(db, org_id) == []


def test_seed_all_orgs_covers_existing_orgs(env):
    ids = [_org("A"), _org("B")]
    with session_scope() as db:
        out = ed.seed_all_orgs(db)
    assert sorted(out) == sorted(str(i) for i in ids)


def test_env_seeded_settings_can_be_changed_in_the_ui_and_survive_restart(env):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "owner@acme.example.com", "password": "correct-horse-battery", "organization_name": "Acme"})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    # change the AI provider in the UI
    cid = c.get("/api/llm/configs", headers=h).json()[0]["id"]
    r = c.put(f"/api/llm/configs/{cid}", headers=h, json={"label": "Mine", "provider": "openai", "model": "gpt-x", "api_key": "sk-ui-KEY-5678"})
    assert r.status_code == 200 and r.json()["model"] == "gpt-x"
    # change Truckstop in the UI (production creds + a post-as user)
    r = c.put("/api/truckstop/credentials", headers=h, json={"environment": "production", "client_id": "ui-cid-0001", "client_secret": "ui-secret",
                                                              "username": "ui@acme.example.com", "password": "ui-pw", "post_as_user_id": "GUID-9"})
    assert r.status_code == 200 and r.json()["environment"] == "production" and r.json()["post_as_user_id"] == "GUID-9"
    # simulate a restart: startup seeding must leave the UI values alone
    with session_scope() as db:
        assert ed.seed_all_orgs(db) == {}
    cfgs = c.get("/api/llm/configs", headers=h).json()
    assert [(x["label"], x["model"]) for x in cfgs] == [("Mine", "gpt-x")]
    st = c.get("/api/truckstop/status", headers=h).json()
    assert st["environment"] == "production" and st["username"] == "ui@acme.example.com" and st["client_id_masked"].endswith("0001")


def test_new_organizations_get_the_next_series_and_hold_posting_as_someone_else(env, monkeypatch):
    from app.services.rules import get_rules
    with session_scope() as db:
        start = ed.next_series(db)
    first, second = _org("First"), _org("Second")
    with session_scope() as db:
        ed.setup_new_org(db, first)   # env Truckstop without a post-as user: posting stays on
        assert db.get(Organization, first).load_series == start
        assert get_rules(db, first)["auto_posting_enabled"] is True
    monkeypatch.setattr(env, "truckstop_post_as_user_id", "user-of-someone-else")
    with session_scope() as db:
        ed.setup_new_org(db, second)  # would post as another person's Truckstop user: held
        assert db.get(Organization, second).load_series == start + 1
        assert get_rules(db, second)["auto_posting_enabled"] is False


def test_new_signup_gets_defaults(env):
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "owner@acme.example.com", "password": "correct-horse-battery", "organization_name": "Acme"})
    assert r.status_code == 200
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert c.get("/api/truckstop/status", headers=h).json()["configured"] is True
    cfgs = c.get("/api/llm/configs", headers=h).json()
    assert len(cfgs) == 1 and cfgs[0]["is_active"] is True and "ENV-KEY" not in str(cfgs)
