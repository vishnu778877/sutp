"""Pause / resume email processing (services/pause.py, /api/processing)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from app.api import deps
from app.db import session_scope
from app.main import app
from app.models import ActivityLog, BackgroundJob, ConnectedEmailAccount, GmailMessage
from app.services import orchestrator as orch
from app.services import pause
from app.services.gmail import service as g
from app.services.jobs import enqueue
from app.worker import handle_job
from .helpers import add_message
from .test_units import FakeGmail, gmail_msg

client = TestClient(app)
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _reset_limits():
    deps._hits.clear()


def _queued(org, mid, received_at):
    lid = add_message(org, "load", mid=mid, thread=mid)
    with session_scope() as db:
        db.get(GmailMessage, lid).received_at = received_at
        enqueue(db, "process_message", {"message_id": str(lid)}, org_id=org["org_id"], dedupe_key=f"msg:{lid}")
    return lid


def _status(lid):
    with session_scope() as db:
        return db.get(GmailMessage, lid).status


def test_paused_org_fetches_nothing_and_ai_jobs_wait_without_using_an_attempt(org):
    with session_scope() as db:
        pause.pause(db, org["org_id"], "ops@acme.test")
    with session_scope() as db:
        g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), FakeGmail([gmail_msg()]))
        assert db.scalar(select(func.count()).select_from(GmailMessage)) == 0
    for t in ("process_message", "validate_load"):
        with session_scope() as db, pytest.raises(orch.JobDeferred):
            handle_job(db, SimpleNamespace(job_type=t, payload={"message_id": "x", "load_id": "x"}, org_id=org["org_id"]))
    with session_scope() as db:  # resumed: fetching works again
        pause.resume(db, org["org_id"], "ops@acme.test", None)
    with session_scope() as db:
        g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), FakeGmail([gmail_msg()]))
        assert db.scalar(select(func.count()).select_from(GmailMessage)) == 1


def test_resume_from_the_pause_skips_nothing(org):
    old = _queued(org, "a", NOW - timedelta(hours=5))
    with session_scope() as db:
        pause.pause(db, org["org_id"], "ops@acme.test")
        out = pause.resume(db, org["org_id"], "ops@acme.test", None)
    assert out["skipped"] == 0 and _status(old) == "RECEIVED"


def test_resume_from_a_chosen_time_skips_older_waiting_emails_and_mail_before_it(org):
    old = _queued(org, "a", NOW - timedelta(hours=3))
    recent = _queued(org, "b", NOW - timedelta(minutes=20))
    with session_scope() as db:
        pause.pause(db, org["org_id"], "ops@acme.test")
        out = pause.resume(db, org["org_id"], "ops@acme.test", NOW - timedelta(hours=1))
    assert out["skipped"] == 1 and _status(old) == "IGNORED" and _status(recent) == "RECEIVED"
    with session_scope() as db:
        jobs = {j.payload["message_id"]: j.status for j in db.scalars(select(BackgroundJob))}
        assert jobs[str(old)] == "DONE" and jobs[str(recent)] == "PENDING"
        rules = __import__("app.services.rules", fromlist=["get_rules"]).get_rules(db, org["org_id"])
        assert not g.passes_filters(rules, "s@c.test", "Load", NOW - timedelta(hours=2))  # before the start: not fetched
        assert g.passes_filters(rules, "s@c.test", "Load", NOW - timedelta(minutes=5))
        assert db.scalar(select(ActivityLog).where(ActivityLog.action == "processing_resumed")) is not None


def _admin():
    r = client.post("/api/auth/register", json={"email": "p@acme.example.com", "password": "correct-horse-battery",
                                                "full_name": "P", "organization_name": "Acme"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_api_pause_resume_and_rules_page_cannot_unpause():
    h = _admin()
    assert client.get("/api/processing", headers=h).json()["paused"] is False
    st = client.post("/api/processing/pause", headers=h).json()
    assert st["paused"] is True and st["paused_by"] == "p@acme.example.com"
    rules = client.get("/api/rules", headers=h).json()
    client.put("/api/rules", headers=h, json={**rules, "processing": {"paused": False}})  # an old page saving everything
    assert client.get("/api/processing", headers=h).json()["paused"] is True
    bad = client.post("/api/processing/resume", headers=h, json={"mode": "since"})
    assert bad.status_code == 422
    fut = (NOW + timedelta(hours=2)).isoformat()
    assert client.post("/api/processing/resume", headers=h, json={"mode": "since", "since": fut}).status_code == 422
    ok = client.post("/api/processing/resume", headers=h, json={"mode": "now"}).json()
    assert ok["paused"] is False and ok["resume_from"] and ok["skipped"] == 0
