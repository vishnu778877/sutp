"""End-of-day clear: loads live on Truckstop are removed once a day at the set local time (default 3:30 PM Arizona)."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import func, select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import AutomationRule, BackgroundJob, TruckstopPostedLoad
from app.services import daily_clear
from app.services.rules import save_rules
from app.services.truckstop.client import TruckstopRejected
from app.worker import handle_job
from .helpers import *  # noqa

AZ = ZoneInfo("America/Phoenix")


def _az(day, hh, mm):
    return datetime(2026, 12, day, hh, mm, tzinfo=AZ).astimezone(timezone.utc)


def _posted(org, mid="m1", ref="REF123"):
    body = body_for_complete().replace("REF123", ref)
    m = add_message(org, body, subject=f"Load {ref}", thread=mid, mid=mid)
    fields = complete_fields(body)
    fields["customer_load_reference"] = [cand(ref, ref)]
    (lid,) = run_pipeline(org, m, FakeLLM(extraction={"loads": [{"fields": fields}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    return lid


def _set_posted_at(lid, when):
    with session_scope() as db:
        db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == lid)).posted_at = when


def _enable(org, **kw):
    with session_scope() as db:
        save_rules(db, org["org_id"], {"daily_clear": {"enabled": True, **kw}})


def _tick(now):
    with session_scope() as db:
        return daily_clear.schedule_due(db, now)


def _run_clear_jobs():
    with session_scope() as db:
        ids = [j.id for j in db.scalars(select(BackgroundJob).where(BackgroundJob.job_type == "clear_posted",
                                                                    BackgroundJob.status == "PENDING"))]
    for jid in ids:
        with session_scope() as db:
            job = db.get(BackgroundJob, jid)
            handle_job(db, job)
            job.status = "DONE"
    return len(ids)


def test_cutoff_is_the_latest_330_pm_arizona():
    cfg = dict(daily_clear.DEFAULTS)
    assert daily_clear.latest_cutoff(cfg, _az(16, 15, 29)) == _az(15, 15, 30)
    assert daily_clear.latest_cutoff(cfg, _az(16, 15, 30)) == _az(16, 15, 30)
    assert daily_clear.latest_cutoff(cfg, _az(16, 23, 0)) == _az(16, 15, 30)


def test_off_by_default_nothing_removed(org, mock_ts):
    lid = _posted(org)
    _set_posted_at(lid, _az(16, 9, 0))
    assert _tick(_az(16, 16, 0)) == 0 and _tick(_az(17, 16, 0)) == 0
    assert status_of(lid) == S.POSTED_SUCCESSFULLY and mock_ts.deleted == []


def test_turning_on_waits_for_the_next_cutoff_then_clears_once(org, mock_ts):
    early = _posted(org, "m1", "REF1")
    _set_posted_at(early, _az(16, 9, 0))
    _enable(org)
    assert _tick(_az(16, 10, 0)) == 0  # switched on mid-morning: the board is not wiped right away
    assert _tick(_az(16, 15, 0)) == 0  # before 3:30
    late = _posted(org, "m2", "REF2")
    _set_posted_at(late, _az(16, 15, 45))  # posted after the cutoff (the tick runs at 15:40 below)
    assert _tick(_az(16, 15, 40)) == 1
    assert _tick(_az(16, 15, 41)) == 0  # once a day
    assert _run_clear_jobs() == 1
    assert status_of(early) == S.IGNORED and mock_ts.delete_reasons == ["1"]  # Expired
    assert status_of(late) == S.POSTED_SUCCESSFULLY  # stays up until the next day's clear
    assert _tick(_az(17, 15, 30)) == 1 and _run_clear_jobs() == 1
    assert status_of(late) == S.IGNORED


def test_catches_up_after_downtime_and_settings_save_cannot_reset_it(org, mock_ts):
    _enable(org)
    _tick(_az(15, 16, 0))
    lid = _posted(org)
    _set_posted_at(lid, _az(16, 9, 0))
    assert _tick(_az(17, 8, 0)) == 1  # worker was down at 3:30 yesterday: catches up when it is back
    assert _run_clear_jobs() == 1 and status_of(lid) == S.IGNORED


def test_already_removed_on_truckstop_is_recorded_without_error(org, mock_ts):
    lid = _posted(org)
    _set_posted_at(lid, _az(16, 9, 0))
    _enable(org)
    _tick(_az(15, 16, 0))

    def gone(guid, reason, comment=""):
        raise TruckstopRejected("not found", status=404)
    mock_ts.delete_load = gone
    assert _tick(_az(16, 15, 30)) == 1 and _run_clear_jobs() == 1
    assert status_of(lid) == S.IGNORED
    with session_scope() as db:
        assert db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == lid)).deleted_at is not None


def test_cleared_load_sent_again_posts_fresh(org, mock_ts):
    lid = _posted(org, "m1", "REF9")
    _set_posted_at(lid, _az(16, 9, 0))
    _enable(org)
    _tick(_az(15, 16, 0))
    _tick(_az(16, 15, 30))
    _run_clear_jobs()
    again = _posted(org, "m2", "REF9")  # asserts POSTED_SUCCESSFULLY: not treated as a duplicate
    assert again != lid


def test_rules_api_validates_and_keeps_scheduler_state():
    from fastapi.testclient import TestClient
    from app.api import deps
    from app.main import app
    deps._hits.clear()
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "dc@acme.example.com", "password": "correct-horse-battery",
                                           "full_name": "A", "organization_name": "Acme"})
    assert r.status_code == 200, r.text
    d = r.json()
    h = {"Authorization": f"Bearer {d['access_token']}"}
    assert c.get("/api/rules", headers=h).json()["daily_clear"] == {"enabled": False, "time": "15:30",
                                                                     "timezone": "America/Phoenix", "include_manual": True}
    assert c.put("/api/rules", json={"daily_clear": {"enabled": True, "time": "25:00"}}, headers=h).status_code == 422
    assert c.put("/api/rules", json={"daily_clear": {"enabled": True, "timezone": "Mars/Base"}}, headers=h).status_code == 422
    org_id = d.get("organization", {}).get("id") or c.get("/api/auth/me", headers=h).json()["organization"]["id"]
    with session_scope() as db:
        save_rules(db, org_id, {"daily_clear_last_cutoff": "2026-12-16T22:30:00+00:00"})
    # the page sends back the whole rules object, with a stale state value: it must not reset the scheduler's state
    r = c.put("/api/rules", json={"daily_clear": {"enabled": True, "time": "15:30"}, "daily_clear_last_cutoff": None}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["daily_clear"]["enabled"] is True
    assert r.json()["daily_clear_last_cutoff"] == "2026-12-16T22:30:00+00:00"


def test_settings_validation():
    assert daily_clear.valid_settings({"time": "15:30", "timezone": "America/Phoenix"}) is None
    assert daily_clear.valid_settings({"time": "3:30pm"})
    assert daily_clear.valid_settings({"timezone": "Mars/Base"})


def _listed(org, **kw):
    from types import SimpleNamespace
    from app.api.loads import list_loads
    args = dict(statuses="", q="", sort="received_at", order="desc", page=1, page_size=200, date_from=None, date_to=None,
                equipment=None, origin=None, destination=None, archived="", owner=None)
    args.update(kw)
    with session_scope() as db:
        return {i["id"] for i in list_loads(**args, ctx=SimpleNamespace(org_id=org["org_id"], sees_all=True), db=db)["items"]}


def test_cleared_loads_are_archived_hidden_but_still_searchable(org, mock_ts):
    from app.models import Load
    cleared = _posted(org, "m1", "REF-A")
    _set_posted_at(cleared, _az(16, 9, 0))
    old_dup = _posted(org, "m2", "REF-B")
    with session_scope() as db:  # an ignored load from earlier in the day is tidied away too
        load = db.get(Load, old_dup)
        load.status, load.updated_at = S.IGNORED, _az(16, 8, 0)
        db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == old_dup)).deleted_at = _az(16, 8, 0)
    review = _posted(org, "m3", "REF-C")
    _set_posted_at(review, _az(16, 16, 0))  # posted after the cutoff: stays live and listed
    _enable(org)
    _tick(_az(15, 16, 0))
    assert _tick(_az(16, 15, 30)) == 1 and _run_clear_jobs() == 1
    c, o, r = str(cleared), str(old_dup), str(review)
    assert _listed(org) == {r}  # the list is clean
    assert _listed(org, archived="only") == {c, o}
    assert _listed(org, archived="all") == {c, o, r}
    assert c in _listed(org, q="REF-A")  # a customer calls about it: search still finds it
    # re-posting an archived load brings it back on the list
    assert orch.revalidate_and_post(org["org_id"], cleared, actor="tester") == S.POSTED_SUCCESSFULLY
    assert c in _listed(org)


def test_erase_all_load_data_keeps_live_loads_unless_removed(org, mock_ts):
    from app.models import GmailMessage, Load
    from app.services import erase
    live = _posted(org, "m1", "REF-L")
    other = _posted(org, "m2", "REF-O")
    orch.delete_posted(org["org_id"], other, "1", "", "tester")
    with session_scope() as db:
        assert erase.preview(db, org["org_id"]) == {"loads": 2, "live_on_truckstop": 1}
    out = erase.erase_all(org["org_id"], remove_live=False, actor="tester")
    assert out["loads_erased"] == 1 and out["kept_live"] == 1  # a live load is never erased while it is live
    assert status_of(live) == S.POSTED_SUCCESSFULLY
    out = erase.erase_all(org["org_id"], remove_live=True, actor="tester")
    assert out["removed_from_truckstop"] == 1 and out["loads_erased"] == 1 and mock_ts.loads == {}
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Load)) == 0
        assert db.scalar(select(func.count()).select_from(GmailMessage)) == 2  # emails are kept
    nxt = _posted(org, "m3", "REF-N")  # new loads keep counting up
    with session_scope() as db:
        assert db.get(Load, nxt).internal_load_id == "LD-000003"


def test_full_erase_resets_dashboard_and_partial_erase_does_not(org, mock_ts):
    from app.services import erase
    from app.services.rules import get_rules
    a = _posted(org, "m1", "REF-1")
    b = _posted(org, "m2", "REF-2")
    orch.delete_posted(org["org_id"], a, "1", "", "tester")
    orch.delete_posted(org["org_id"], b, "1", "", "tester")
    out = erase.erase_all(org["org_id"], remove_live=False, actor="tester", only=[a])
    assert out["loads_erased"] == 1 and status_of(b) == S.IGNORED
    with session_scope() as db:
        assert get_rules(db, org["org_id"])["dashboard_since"] is None
    erase.erase_all(org["org_id"], remove_live=False, actor="tester")
    with session_scope() as db:
        assert get_rules(db, org["org_id"])["dashboard_since"] is not None


def test_loads_posted_by_hand_on_truckstop_are_removed_too(org, mock_ts):
    ours = _posted(org)
    _set_posted_at(ours, _az(16, 9, 0))
    posted = {"loadStateDescription": "Posted"}
    stop = lambda c, st: {"location": {"city": c, "state": st}}
    mock_ts.loads["hand-early"] = {"loadId": "hand-early", "loadState": posted, "createDateTime": "2026-12-16T16:00:00",
                                   "loadStops": [stop("Mesa", "AZ"), stop("Reno", "NV")]}  # 9:00 AM Arizona
    mock_ts.loads["hand-late"] = {"loadId": "hand-late", "loadState": posted, "createDateTime": "2026-12-16T23:00:00"}  # 4 PM
    mock_ts.loads["hand-expired"] = {"loadId": "hand-expired", "loadState": {"loadStateDescription": "Expired"},
                                     "createDateTime": "2026-12-16T16:00:00"}
    _enable(org)
    _tick(_az(15, 16, 0))
    assert _tick(_az(16, 15, 30)) == 1
    with session_scope() as db:
        job = db.scalar(select(BackgroundJob).where(BackgroundJob.job_type == "clear_manual"))
        handle_job(db, job)
    assert "hand-early" in mock_ts.deleted and mock_ts.delete_reasons[-1] == "1"
    assert "hand-late" not in mock_ts.deleted and "hand-expired" not in mock_ts.deleted
    assert mock_ts.deleted.count("hand-early") == 1 and len(mock_ts.deleted) == 1  # our own load is left to clear_one
    _run_clear_jobs()
    assert status_of(ours) == S.IGNORED


def test_hand_posted_clear_leaves_other_organizations_postings_alone(org, mock_ts):
    """Two organizations on one Truckstop account: one's clear must not take the other's postings for hand-posted ones."""
    from app.models import Load, Organization
    theirs = _posted(org)
    with session_scope() as db:
        other = Organization(name="Other team")
        db.add(other)
        db.flush()
        db.get(Load, theirs).org_id = other.id
        row = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == theirs))
        row.org_id, guid = other.id, row.truckstop_load_id
    mock_ts.loads[guid].update({"loadState": {"loadStateDescription": "Posted"}, "createDateTime": "2026-12-16T16:00:00"})
    daily_clear.clear_manual(org["org_id"], "2026-12-16T22:30:00+00:00")
    assert guid not in mock_ts.deleted


def test_manual_removal_can_be_switched_off(org, mock_ts):
    _enable(org, include_manual=False)
    _tick(_az(15, 16, 0))
    _tick(_az(16, 15, 30))
    with session_scope() as db:
        assert db.scalar(select(BackgroundJob).where(BackgroundJob.job_type == "clear_manual")) is None


def test_end_of_day_clear_starts_everyones_numbers_over(org, mock_ts):
    from app.models import OrganizationMember
    _enable(org)
    _tick(_az(16, 10, 0))
    from app.models import User
    with session_scope() as db:
        u = User(email="agent@co.example.com", full_name="", password_hash="x")
        db.add(u)
        db.flush()
        db.add(OrganizationMember(org_id=org["org_id"], user_id=u.id, role="member", load_series=22, load_seq=57))
    _tick(_az(16, 15, 0))  # before 3:30: counters kept
    with session_scope() as db:
        assert db.scalar(select(func.max(OrganizationMember.load_seq)).where(OrganizationMember.org_id == org["org_id"])) == 57
    _tick(_az(16, 15, 31))
    with session_scope() as db:
        assert db.scalar(select(func.max(OrganizationMember.load_seq)).where(OrganizationMember.org_id == org["org_id"])) == 0
