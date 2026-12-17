"""AI cost tracking: every AI call is recorded with its tokens, charged to the right person, priced for the owner only."""
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api import deps
from app.db import session_scope
from app.main import app
from app.models import AIUsage, OrganizationMember
from app.services import ai_usage
from app.services.llm.providers import LLMClient
from .helpers import *  # noqa

client = TestClient(app)
PW = "correct-horse-battery"


def _gemini(prompt=1000, out=200, think=300):
    def handler(request):
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": think}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _company():
    deps._hits.clear()
    r = client.post("/api/auth/register", json={"email": "owner@platform.example.com", "password": PW, "organization_name": "Co"})
    oh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    chris = client.post("/api/users", headers=oh, json={"email": "chris@co.example.com", "password": PW, "role": "admin"}).json()
    ch = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "chris@co.example.com", "password": PW}).json()["access_token"]}
    return r.json()["organization"]["id"], oh, ch, chris


def test_every_call_is_recorded_for_the_right_person_and_priced():
    org_id, oh, ch, chris = _company()
    llm = LLMClient("gemini", "gemini-2.5-flash", "k", http=_gemini())
    llm.org_id = org_id
    with ai_usage.scope(chris["id"], "reading emails"):
        assert llm.generate_json("s", "u").data == {"ok": True}
    llm.generate_json("s", "u")  # outside any scope: shared / system
    with session_scope() as db:
        rows = db.scalars(select(AIUsage)).all()
        assert len(rows) == 2
        mine = next(r for r in rows if r.user_id is not None)
        assert (str(mine.user_id), mine.purpose, mine.input_tokens, mine.output_tokens, mine.thinking_tokens) == \
               (chris["id"], "reading emails", 1000, 200, 300)
    rep = client.get("/api/admin/ai-usage", headers=oh).json()
    per = {p["name"]: p for p in rep["people"]}
    # 1000 in x $0.30 + (200 out + 300 thinking) x $2.50 per 1M
    assert abs(per[chris["full_name"] or chris["email"]]["today"] - (1000 * 0.30 + 500 * 2.50) / 1e6) < 1e-9
    assert "Shared / system" in per and rep["unpriced_models"] == []


def test_unknown_models_need_a_price_and_only_the_owner_sees_costs():
    org_id, oh, ch, chris = _company()
    llm = LLMClient("gemini", "gemini-9-flash", "k", http=_gemini(prompt=2_000_000, out=0, think=0))
    llm.org_id = org_id
    with ai_usage.scope(chris["id"], "checking loads"):
        llm.generate_json("s", "u")
    assert client.get("/api/admin/ai-usage", headers=ch).status_code == 403  # a lead does not see the AI bill
    rep = client.get("/api/admin/ai-usage", headers=oh).json()
    assert rep["unpriced_models"] == ["gemini-9-flash"]
    assert client.put("/api/admin/ai-prices", headers=ch, json={"gemini-9-flash": {"input": 1, "output": 2}}).status_code == 403
    assert client.put("/api/admin/ai-prices", headers=oh, json={"gemini-9-flash": {"input": "x"}}).status_code == 422
    assert client.put("/api/admin/ai-prices", headers=oh, json={"gemini-9-flash": {"input": 0.5, "output": 3}}).status_code == 200
    rep = client.get("/api/admin/ai-usage", headers=oh).json()
    assert rep["unpriced_models"] == [] and abs(rep["total"]["today"] - 1.0) < 1e-9  # 2M input tokens x $0.50
    # the rules page cannot change prices
    client.put("/api/rules", headers=ch, json={"ai_prices": {"gemini-9-flash": {"input": 0, "output": 0}}})
    assert abs(client.get("/api/admin/ai-usage", headers=oh).json()["total"]["today"] - 1.0) < 1e-9


def test_a_failing_tracker_never_breaks_the_ai_call(monkeypatch):
    org_id, *_ = _company()
    monkeypatch.setattr(ai_usage, "session_scope", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
    llm = LLMClient("gemini", "gemini-2.5-flash", "k", http=_gemini())
    llm.org_id = org_id
    assert llm.generate_json("s", "u").data == {"ok": True}


def test_pipeline_calls_are_charged_to_the_mailbox_owner():
    """The orchestrator's steps set who pays: reading an email goes to the person whose mailbox it arrived in."""
    from app.services import orchestrator as orch
    seen = []

    class Spy(FakeLLM):
        def generate_json(self, *a, **k):
            seen.append(dict(ai_usage._scope.get() or {}))
            return super().generate_json(*a, **k)

    org_id, oh, ch, chris = _company()
    from app.models import ConnectedEmailAccount
    with session_scope() as db:
        a = ConnectedEmailAccount(org_id=org_id, user_id=chris["id"], email="chris@co.example.com", refresh_token_enc="x")
        db.add(a)
        db.flush()
        acct = a.id
    ids = {"org_id": org_id, "account_id": acct}
    body = body_for_complete()
    mid = add_message(ids, body)
    run_pipeline(ids, mid, Spy(extraction={"loads": [{"fields": complete_fields(body)}]}), post=False)
    assert seen and all(str(s.get("user_id")) == chris["id"] for s in seen)
    assert seen[0]["purpose"] == "reading emails"
