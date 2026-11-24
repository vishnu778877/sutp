"""Near-real-time polling: 5 s minimum interval, short rescan window, due-sync scheduling."""
from datetime import timedelta
from types import SimpleNamespace
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.api import deps
from app.db import session_scope
from app.main import app
from app.models import ConnectedEmailAccount, GmailSyncState, utcnow
from app.services.gmail import service as gmail


def test_frequency_floor_and_default():
    assert gmail.sync_frequency(SimpleNamespace(config={"sync_frequency_seconds": 1})) == gmail.MIN_SYNC_SECONDS == 5
    assert gmail.sync_frequency(SimpleNamespace(config={"sync_frequency_seconds": 5})) == 5
    assert gmail.sync_frequency(SimpleNamespace(config={})) == gmail.DEFAULT_SYNC_SECONDS
    assert gmail.DEFAULT_SYNC_SECONDS >= 5


def test_api_accepts_5_seconds_and_rejects_less():
    deps._hits.clear()
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "o@acme.example.com", "password": "correct-horse-battery", "organization_name": "Acme"})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    with session_scope() as db:  # the interval is stored on the connected mailbox
        db.add(ConnectedEmailAccount(org_id=r.json()["organization"]["id"], email="ops@acme.example.com", refresh_token_enc="x"))
    assert c.put("/api/gmail/config", headers=h, json={"sync_frequency_seconds": 4}).status_code == 422
    assert c.put("/api/gmail/config", headers=h, json={"sync_frequency_seconds": 5}).status_code == 200
    assert c.get("/api/gmail/status", headers=h).json()["config"]["sync_frequency_seconds"] == 5


def test_rescan_window_is_short():
    assert gmail.RESCAN_OVERLAP <= timedelta(hours=1)


def test_due_accounts_are_queued_by_the_scheduler(org):
    with session_scope() as db:
        acct = db.get(ConnectedEmailAccount, org["account_id"])
        acct.status = "CONNECTED"
        db.add(GmailSyncState(org_id=acct.org_id, account_id=acct.id, next_sync_at=utcnow() - timedelta(seconds=1)))
    with session_scope() as db:
        assert gmail.schedule_due_syncs(db) == 1
    with session_scope() as db:  # not due again until its interval passes (and the job is de-duplicated meanwhile)
        st = db.scalar(select(GmailSyncState))
        st.next_sync_at = utcnow() + timedelta(seconds=5)
        assert gmail.schedule_due_syncs(db) == 0
