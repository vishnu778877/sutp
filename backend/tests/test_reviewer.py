"""Second-opinion AI review agent: runs before automatic posting, flags but never edits, cannot be bypassed by an outage."""
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import ActivityLog, BackgroundJob, Load, LoadValidationResult
from app.services import orchestrator as orch
from app.services.jobs import enqueue
from app.services.llm.providers import LLMError
from app.services.rules import save_rules
from .helpers import *  # noqa

CFG = SimpleNamespace(provider="groq-like", model="reviewer-1")


def use_reviewer(monkeypatch, review):
    r = FakeLLM(review=review)
    monkeypatch.setattr(orch, "review_llm", lambda db, org_id: (r, CFG))
    return r


def issues_of(lid):
    with session_scope() as db:
        return db.scalar(select(LoadValidationResult).where(LoadValidationResult.load_id == lid)
                         .order_by(LoadValidationResult.created_at.desc()).limit(1)).issues


def complete():
    body = body_for_complete()
    return body, {"loads": [{"fields": complete_fields(body)}]}


def test_approved_load_is_posted_and_the_reviewer_saw_the_email_and_the_values(org, mock_ts, monkeypatch):
    rev = use_reviewer(monkeypatch, None)
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY and mock_ts.create_calls == 1
    prompt = rev.review_prompts[0]
    assert body in prompt and '"pickup_city (Pickup City)": "Dallas"' in prompt and "load 1 of 1" in prompt
    with session_scope() as db:
        act = db.scalar(select(ActivityLog).where(ActivityLog.action == "ai_review"))
        assert "approved" in act.message and "groq-like/reviewer-1" in act.message


def test_reviewer_error_holds_the_load_for_a_person_with_its_suggestion(org, mock_ts, monkeypatch):
    use_reviewer(monkeypatch, {"verdict": "flag", "summary": "weight unit", "problems": [
        {"field": "weight (Weight)", "severity": "error", "problem": "The email weight is 40,000 lbs but the rate says per mile.",
         "suggested_value": 40000, "evidence": "40,000 lbs"}]})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and mock_ts.create_calls == 0
    (i,) = [i for i in issues_of(lid) if i["kind"] == "ai_review"]
    assert i["severity"] == "error" and i["field"] == "weight" and i["suggested_value"] == 40000
    assert i["message"].startswith("AI reviewer:") and "Suggested: 40000" in i["message"]


def test_a_person_can_overrule_the_reviewer_by_revalidating(org, mock_ts, monkeypatch):
    rev = use_reviewer(monkeypatch, {"verdict": "flag", "problems": [
        {"field": "rate", "severity": "error", "problem": "rate looks wrong", "evidence": "$2500"}]})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    calls = len(rev.review_prompts)
    assert orch.revalidate_and_post(org["org_id"], lid, actor="dispatcher@acme.example.com") == S.POSTED_SUCCESSFULLY
    assert len(rev.review_prompts) == calls  # the person's decision is final: not sent to the reviewer again


def test_reviewer_claim_with_a_quote_not_in_the_email_cannot_block(org, mock_ts, monkeypatch):
    use_reviewer(monkeypatch, {"verdict": "flag", "problems": [
        {"field": "weight", "severity": "error", "problem": "email says 4,000 kg", "evidence": "4,000 kg net"}]})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        assert db.scalar(select(Load).where(Load.id == lid)).posted_at is not None


def test_warnings_are_recorded_but_do_not_block(org, mock_ts, monkeypatch):
    use_reviewer(monkeypatch, {"verdict": "approve", "problems": [
        {"field": "commodity", "severity": "warning", "problem": "commodity is vague", "evidence": "general freight"}]})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


def test_broken_reviewer_sends_the_load_to_a_person_instead_of_posting_unchecked(org, mock_ts, monkeypatch):
    use_reviewer(monkeypatch, LLMError("model output failed schema validation: verdict missing"))
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and mock_ts.create_calls == 0
    assert any(i["code"] == "ai_review_unavailable" for i in issues_of(lid))


def test_busy_reviewer_waits_without_using_an_attempt_and_without_posting(org, mock_ts, monkeypatch):
    from app import worker
    use_reviewer(monkeypatch, LLMError("openai_compatible HTTP 429: TPM; gemini HTTP 429: RPM"))
    body, ext = complete()
    mid = add_message(org, body)
    orch.active_llm = lambda db, org_id: (FakeLLM(extraction=ext), SimpleNamespace(provider="fake", model="f"))
    with session_scope() as db:
        orch.process_message(db, mid)  # queues the validate_load job, which runs the review
    assert worker.run_one()
    with session_scope() as db:
        job = db.scalar(select(BackgroundJob).where(BackgroundJob.job_type == "validate_load"))
        load = db.scalar(select(Load))
        assert job.status == "PENDING" and job.attempts == 0 and "AI reviewer busy" in job.last_error
        assert load.status == S.EXTRACTION_COMPLETED and mock_ts.create_calls == 0


def test_review_can_be_switched_off(org, mock_ts, monkeypatch):
    rev = use_reviewer(monkeypatch, {"verdict": "flag", "problems": [
        {"field": "rate", "severity": "error", "problem": "x", "evidence": "$2500"}]})
    with session_scope() as db:
        save_rules(db, org["org_id"], {"ai_review_enabled": False})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY and rev.review_prompts == []


def test_multi_load_email_tells_the_reviewer_which_load(org, mock_ts, monkeypatch):
    rev = use_reviewer(monkeypatch, None)
    body, ext = complete()
    f2 = dict(ext["loads"][0]["fields"], customer_load_reference=[cand("ROUND-TRIP-2", "ROUND-TRIP-2")],
              delivery_city=[cand("Dallas", "Dallas, TX")], delivery_state=[cand("TX", "Dallas, TX")],
              pickup_city=[cand("Atlanta", "Atlanta, GA")], pickup_state=[cand("GA", "Atlanta, GA")])
    body += " Return load ROUND-TRIP-2: Atlanta, GA back to Dallas, TX."
    run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [ext["loads"][0], {"fields": f2}]}))
    assert any("load 2 of 2" in p for p in rev.review_prompts)


def test_paraphrased_quote_still_counts_when_the_suggested_value_is_in_the_email(org, mock_ts, monkeypatch):
    use_reviewer(monkeypatch, {"verdict": "flag", "problems": [
        {"field": "rate", "severity": "error", "problem": "rate belongs to another row", "suggested_value": 2500.0,
         "evidence": "rate 2500 dollars flat"}]})
    body, ext = complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction=ext))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
