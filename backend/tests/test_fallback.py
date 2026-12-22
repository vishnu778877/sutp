"""Backup AI provider: automatic fallback, cooldown, API rules, Groq JSON retry, env seeding, activity log."""
import json
from types import SimpleNamespace
import httpx
import pytest
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.api import deps
from app.config import get_settings
from app.db import session_scope
from app.main import app
from app.models import ActivityLog, LLMConfiguration, LoadExtractionResult
from app.security import encrypt
from app.services import env_defaults as ed
from app.services import orchestrator as orch
from app.services.llm import fallback as fb
from app.services.llm.factory import active_llm
from app.services.llm.fallback import FallbackLLM
from app.services.llm.providers import LLMClient, LLMError, LLMResult, LLMTruncated
from .helpers import *  # noqa


@pytest.fixture(autouse=True)
def _fresh_cooldowns():
    fb._cooldown_until.clear()
    deps._hits.clear()
    yield
    fb._cooldown_until.clear()


class Scripted:
    """Stand-in client: pops scripted outcomes (an Exception is raised, anything else is returned as the JSON answer)."""
    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    def generate_json(self, system, user, schema=None, max_tokens=8000):
        self.calls += 1
        o = self.outcomes.pop(0) if self.outcomes else {"ok": True}
        if isinstance(o, Exception):
            raise o
        return LLMResult(o, {}, "")


def cfg(name):
    return SimpleNamespace(id=name, provider="p-" + name, model="m-" + name)


def test_backup_answers_when_primary_fails_and_event_is_recorded():
    a, b = Scripted(LLMError("gemini HTTP 429: quota")), Scripted({"from": "backup"})
    llm = FallbackLLM(a, cfg("a"), b, cfg("b"))
    assert llm.generate_json("s", "u").data == {"from": "backup"}
    assert llm.last_cfg.id == "b" and len(llm.events) == 1
    assert llm.events[0]["from"] == "p-a/m-a" and llm.events[0]["to"] == "p-b/m-b" and "429" in llm.events[0]["reason"]


def test_primary_is_used_normally_and_no_event():
    a, b = Scripted({"from": "primary"}), Scripted({"from": "backup"})
    llm = FallbackLLM(a, cfg("a"), b, cfg("b"))
    assert llm.generate_json("s", "u").data == {"from": "primary"} and b.calls == 0 and llm.events == [] and llm.last_cfg.id == "a"


def test_failed_primary_is_skipped_for_a_cooldown_then_tried_last():
    a, b = Scripted(LLMError("HTTP 503 overloaded")), Scripted({"n": 1}, {"n": 2}, LLMError("HTTP 500"))
    llm = FallbackLLM(a, cfg("a"), b, cfg("b"))
    llm.generate_json("s", "u")                    # primary fails, backup answers
    llm.generate_json("s", "u")                    # primary is cooling down: backup goes first, primary not called again
    assert a.calls == 1 and b.calls == 2
    a.outcomes.append({"n": 3})
    assert llm.generate_json("s", "u").data == {"n": 3}  # backup fails now, so the cooling primary is the last resort
    assert a.calls == 2


def test_bad_json_falls_back_without_a_cooldown_and_truncation_does_not():
    a, b = Scripted(LLMError("model returned malformed JSON: x")), Scripted({"ok": 1})
    llm = FallbackLLM(a, cfg("a"), b, cfg("b"))
    assert llm.generate_json("s", "u").data == {"ok": 1}
    assert not fb._cooldown_until                  # one bad generation is not an outage
    t = FallbackLLM(Scripted(LLMTruncated("cut off")), cfg("a"), Scripted({"never": 1}), cfg("b"))
    with pytest.raises(LLMTruncated):              # the caller retries the SAME model with a bigger limit
        t.generate_json("s", "u")


def test_both_failing_raises_one_clear_error():
    llm = FallbackLLM(Scripted(LLMError("HTTP 429 a")), cfg("a"), Scripted(LLMError("HTTP 401 b")), cfg("b"))
    with pytest.raises(LLMError, match="p-a/m-a.*429.*p-b/m-b.*401"):
        llm.generate_json("s", "u")


def test_openai_compatible_retries_without_json_mode_when_the_host_rejects_it():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "Failed to generate JSON. Please adjust your prompt."}})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '```json\n{"ok": true}\n```'}}]})
    client = LLMClient("openai_compatible", "m", "k", base_url="https://api.example.com/v1",
                       http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.generate_json("s", "u").data == {"ok": True}
    assert len(bodies) == 2 and "response_format" in bodies[0] and "response_format" not in bodies[1]
    with pytest.raises(LLMError):                  # unrelated errors are not swallowed
        LLMClient("openai", "m", "k", http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")))).generate_json("s", "u")


def _register(c, email="o@acme.example.com"):
    r = c.post("/api/auth/register", json={"email": email, "password": "correct-horse-battery", "organization_name": "Acme"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _add(c, h, label, provider="gemini", model="m"):
    body = {"label": label, "provider": provider, "model": model, "api_key": "k-" + label + "-1234"}
    if provider == "openai_compatible":
        body["base_url"] = "https://api.groq.com/openai/v1"
    r = c.post("/api/llm/configs", headers=h, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_backup_api_rules():
    c = TestClient(app)
    h = _register(c)
    a, b, third = _add(c, h, "A"), _add(c, h, "B"), _add(c, h, "C")
    assert a["is_active"] and not a["is_fallback"]
    assert c.post(f"/api/llm/configs/{a['id']}/fallback", headers=h).status_code == 422          # active cannot be the backup
    assert c.post(f"/api/llm/configs/{b['id']}/fallback", headers=h).json()["is_fallback"] is True
    assert c.post(f"/api/llm/configs/{third['id']}/fallback", headers=h).json()["is_fallback"] is True  # only one backup: B is cleared
    flags = {x["label"]: x["is_fallback"] for x in c.get("/api/llm/configs", headers=h).json()}
    assert flags == {"A": False, "B": False, "C": True}
    c.post(f"/api/llm/configs/{third['id']}/activate", headers=h)                                 # activating the backup promotes it
    flags = {x["label"]: (x["is_active"], x["is_fallback"]) for x in c.get("/api/llm/configs", headers=h).json()}
    assert flags["C"] == (True, False) and flags["A"] == (False, False)
    assert c.delete(f"/api/llm/configs/{b['id']}/fallback", headers=h).json()["is_fallback"] is False
    assert "k-A-1234" not in c.get("/api/llm/configs", headers=h).text                            # keys stay hidden
    viewer = TestClient(app)
    assert viewer.post(f"/api/llm/configs/{b['id']}/fallback").status_code == 401                 # needs a login


def test_active_llm_returns_a_fallback_wrapper_only_when_a_backup_exists():
    c = TestClient(app)
    h = _register(c)
    a, b = _add(c, h, "A"), _add(c, h, "B", provider="openai_compatible")
    with session_scope() as db:
        org_id = db.scalar(select(LLMConfiguration.org_id))
        client, used = active_llm(db, org_id)
        assert not isinstance(client, FallbackLLM) and used.label == "A"
    c.post(f"/api/llm/configs/{b['id']}/fallback", headers=h)
    with session_scope() as db:
        client, used = active_llm(db, org_id)
        assert isinstance(client, FallbackLLM) and used.label == "A" and client.backup_cfg.label == "B"


def test_email_is_processed_by_the_backup_and_the_fallback_is_logged(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    primary_cfg, backup_cfg = cfg("a"), SimpleNamespace(id="b", provider="groq-like", model="m-b")
    answers = FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]})
    llm = FallbackLLM(Scripted(*[LLMError("gemini HTTP 429: quota")] * 5), primary_cfg, answers, backup_cfg)
    orch.active_llm = lambda db, org_id: (llm, primary_cfg)
    with session_scope() as db:
        orch.process_message(db, mid)
    with session_scope() as db:
        assert db.scalar(select(LoadExtractionResult.provider)) == "groq-like"                     # recorded who really answered
        acts = [a.action for a in db.scalars(select(ActivityLog))]
        assert "ai_fallback_used" in acts and "email_classified" in acts
    assert llm.events == []                                                                         # events are drained once logged


def test_env_backup_is_seeded_next_to_the_env_primary(monkeypatch):
    from app.models import Organization
    s = get_settings()
    for k, v in dict(llm_provider="gemini", llm_model="gemini-3.1-flash-lite", llm_api_key="AIza-primary-1111",
                     llm_fallback_provider="openai_compatible", llm_fallback_model="openai/gpt-oss-120b",
                     llm_fallback_api_key="gsk_backup_2222", llm_fallback_base_url="https://api.groq.com/openai/v1").items():
        monkeypatch.setattr(s, k, v)
    with session_scope() as db:
        o = Organization(name="Acme")
        db.add(o)
        db.flush()
        org_id = o.id
        assert "llm" in ed.seed_org_from_env(db, org_id)
    with session_scope() as db:
        rows = {r.label: r for r in db.scalars(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id))}
        assert rows["Server default"].is_active and not rows["Server default"].is_fallback
        assert rows["Server backup"].is_fallback and not rows["Server backup"].is_active
        assert rows["Server backup"].base_url == "https://api.groq.com/openai/v1"
        client, used = active_llm(db, org_id)
        assert isinstance(client, FallbackLLM) and client.backup_cfg.model == "openai/gpt-oss-120b"


def test_read_image_gemini_and_openai_shapes():
    import httpx
    from app.services.llm.providers import LLMClient
    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), req.content.decode()
        if "generativelanguage" in seen["url"]:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Dallas | Atlanta"}]}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Dallas | Atlanta"}}]})
    http = httpx.Client(transport=httpx.MockTransport(handler))
    g = LLMClient("gemini", "gemini-3.1-flash-lite", "k", http=http)
    assert g.read_image(b"\x89PNGxx", "image/png") == "Dallas | Atlanta" and "inlineData" in seen["body"]
    o = LLMClient("openai_compatible", "m", "k", base_url="https://x.test/v1", http=http)
    assert o.read_image(b"\x89PNGxx", "image/png") == "Dallas | Atlanta" and "image_url" in seen["body"]


@pytest.mark.parametrize("err, deferred", [("gemini HTTP 429: quota; openai_compatible HTTP 429: TPM", True),
                                           ("gemini request failed: ReadTimeout", True),
                                           ("gemini HTTP 400: API key not valid", False)])
def test_busy_ai_postpones_email_without_using_an_attempt(org, monkeypatch, err, deferred):
    from app import worker
    from app.models import BackgroundJob, GmailMessage, Notification
    from app.services.jobs import enqueue

    class Busy:
        def generate_json(self, *a, **k):
            raise LLMError(err)

    monkeypatch.setattr(orch, "active_llm", lambda db, org_id: (Busy(), SimpleNamespace(provider="p", model="m")))
    mid = add_message(org, body_for_complete())
    with session_scope() as db:
        enqueue(db, "process_message", {"message_id": str(mid)}, org_id=org["org_id"], dedupe_key=f"msg:{mid}")
    assert worker.run_one()
    with session_scope() as db:
        job = db.scalar(select(BackgroundJob))
        msg = db.get(GmailMessage, mid)
        notes = db.scalars(select(Notification).where(Notification.title.like("AI provider busy%"))).all()
        if deferred:  # waits and retries; the attempt is given back, so a long rate limit can never dead-letter the email
            assert job.status == "PENDING" and job.attempts == 0 and "AI provider busy" in job.last_error
            assert msg.status == "RECEIVED" and len(notes) == 1
        else:  # a real configuration error still counts as a failed attempt
            assert job.attempts == 1 and not notes


def test_ai_out_of_credit_shows_a_banner_until_the_ai_answers_again(org, monkeypatch):
    from app import worker
    from app.models import BackgroundJob, Notification
    from app.services.jobs import enqueue
    from app.services.rules import get_rules

    class Broke:
        def generate_json(self, *a, **k):
            raise LLMError('gemini HTTP 402: {"error": {"code": 402, "message": "Your prepayment credits are depleted."}}')

    monkeypatch.setattr(orch, "active_llm", lambda db, org_id: (Broke(), SimpleNamespace(provider="p", model="m")))
    mids = [add_message(org, body_for_complete(), mid=f"m{i}", thread=f"t{i}") for i in range(2)]
    with session_scope() as db:
        for mid in mids:
            enqueue(db, "process_message", {"message_id": str(mid)}, org_id=org["org_id"], dedupe_key=f"msg:{mid}")
    assert worker.run_one() and worker.run_one()
    with session_scope() as db:
        outage = get_rules(db, org["org_id"])["ai_outage"]
        assert outage and outage["kind"] == "credit" and outage["since"]
        notes = db.scalars(select(Notification).where(Notification.title.like("AI credit ran out%"))).all()
        assert len(notes) == 1  # one notice, not one per email
        assert not db.scalars(select(Notification).where(Notification.title.like("AI provider busy%"))).all()
        for job in db.scalars(select(BackgroundJob)):
            assert job.status == "PENDING" and job.attempts == 0  # nothing lost: the emails wait
            job.run_at = job.created_at
    monkeypatch.setattr(orch, "process_message", lambda db, mid: {"classification": "NON_LOAD_EMAIL", "loads": 0})
    assert worker.run_one()
    with session_scope() as db:
        assert get_rules(db, org["org_id"])["ai_outage"] is None
        assert db.scalar(select(ActivityLog).where(ActivityLog.action == "ai_credit_restored")) is not None
