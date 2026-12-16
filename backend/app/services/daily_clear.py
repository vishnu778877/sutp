"""End-of-day clear: once a day, at a set local time (default 3:30 PM Arizona), every load still live on Truckstop is
removed (reason "Expired"). The loads stay in the app, marked deleted, so they can still be looked up; a load sent
again later is not a duplicate of a cleared one and posts fresh.

Only loads posted BEFORE the cutoff are removed, so a load posted at 4 PM stays up until the next day's clear. The
cutoff that was last handled is saved per organization, so the clear runs once per day even with several workers,
restarts or saves of the settings page, and catches up if the worker was down at the cutoff."""
import logging
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from ..db import session_scope
from ..fields import LoadStatus as S
from ..models import AutomationRule, Load, TruckstopPostedLoad, utcnow
from ..state_machine import transition
from .activity import log_activity, notify
from .jobs import enqueue

log = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "time": "15:30", "timezone": "America/Phoenix"}
STATE_KEY = "daily_clear_last_cutoff"  # ISO time (UTC) of the last cutoff handled; written only by the scheduler
REASON = "1"  # Truckstop delete reason code: Expired
COMMENT = "End-of-day clear"
ACTOR = "system: end-of-day clear"
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def valid_settings(cfg) -> str | None:
    """None if fine, else a message for the settings page."""
    if not isinstance(cfg, dict):
        return "daily_clear must be an object"
    if not _TIME.match(str(cfg.get("time", DEFAULTS["time"]))):
        return "End-of-day clear time must be HH:MM (24-hour)"
    try:
        ZoneInfo(str(cfg.get("timezone", DEFAULTS["timezone"])))
    except Exception:
        return "Unknown time zone for the end-of-day clear"
    return None


def latest_cutoff(cfg: dict, now: datetime) -> datetime:
    """The most recent cutoff moment at or before `now` (aware, UTC)."""
    tz = ZoneInfo(cfg.get("timezone") or DEFAULTS["timezone"])
    hh, mm = (int(x) for x in (cfg.get("time") or DEFAULTS["time"]).split(":"))
    local = now.astimezone(tz)
    cut = datetime.combine(local.date(), time(hh, mm), tzinfo=tz)
    if cut > local:
        cut = datetime.combine(local.date() - timedelta(days=1), time(hh, mm), tzinfo=tz)
    return cut.astimezone(timezone.utc)


def schedule_due(db: Session, now: datetime | None = None) -> int:
    """Scheduler tick: for each organization whose cutoff has passed since the last clear, queue a removal job for
    every load posted before the cutoff. Returns the number of loads queued."""
    now = now or utcnow()
    queued = 0
    for row in db.scalars(select(AutomationRule).with_for_update(skip_locked=True)):
        cfg = {**DEFAULTS, **((row.config or {}).get("daily_clear") or {})}
        if not cfg.get("enabled") or valid_settings(cfg):
            continue
        cut = latest_cutoff(cfg, now)
        last = (row.config or {}).get(STATE_KEY)
        if last and datetime.fromisoformat(last) >= cut:
            continue
        row.config = {**(row.config or {}), STATE_KEY: cut.isoformat()}
        if not last:
            continue  # just turned on: start from the next cutoff instead of clearing the board right away
        rows = db.execute(select(TruckstopPostedLoad.load_id).join(Load, Load.id == TruckstopPostedLoad.load_id)
                          .where(TruckstopPostedLoad.org_id == row.org_id, TruckstopPostedLoad.deleted_at.is_(None),
                                 TruckstopPostedLoad.posted_at < cut, Load.status == S.POSTED_SUCCESSFULLY)).all()
        day = cut.astimezone(ZoneInfo(cfg["timezone"])).date().isoformat()
        for (load_id,) in rows:
            if enqueue(db, "clear_posted", {"load_id": str(load_id), "day": day}, org_id=row.org_id,
                       dedupe_key=f"clear:{load_id}:{day}"):
                queued += 1
        # tidy the Loads list: ignored and duplicate loads from before the cutoff are archived too (kept, searchable)
        tidied = db.execute(update(Load).where(Load.org_id == row.org_id, Load.archived_at.is_(None),
                                               Load.status.in_([S.IGNORED, S.DUPLICATE_DETECTED]), Load.updated_at < cut)
                            .values(archived_at=now).execution_options(synchronize_session=False)).rowcount
        log_activity(db, row.org_id, "daily_clear_started", "rules", None,
                     f"End-of-day clear ({cfg['time']} {cfg['timezone']}): removing {len(rows)} load(s) from Truckstop, "
                     f"archiving {tidied} ignored/duplicate load(s)",
                     actor=ACTOR, meta={"cutoff": cut.isoformat(), "loads": len(rows), "archived": tidied, "day": day})
    return queued


def clear_one(org_id, load_id) -> str:
    """Worker job: remove one load from Truckstop. 'deleted', 'gone' (already removed on Truckstop) or 'skipped'."""
    from . import orchestrator as orch
    from .truckstop.client import TruckstopError
    try:
        orch.delete_posted(org_id, load_id, REASON, COMMENT, ACTOR)
        _archive(load_id)
        return "deleted"
    except LookupError:
        return "skipped"  # no longer live (deleted by hand, or posted in another Truckstop environment)
    except TruckstopError as e:
        if e.status != 404:
            raise
    # Truckstop no longer has it (removed on their site): record that, without an error
    with session_scope() as db:
        posted = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == load_id,
                                                             TruckstopPostedLoad.deleted_at.is_(None)))
        load = db.get(Load, load_id)
        if posted is None or load is None:
            return "skipped"
        posted.deleted_at = utcnow()
        if load.status == S.POSTED_SUCCESSFULLY:
            transition(db, load, S.IGNORED, actor=ACTOR, reason="end-of-day clear: already removed on Truckstop")
        load.archived_at = utcnow()
        log_activity(db, org_id, "truckstop_deleted", "load", str(load_id),
                     f"{load.internal_load_id} was already removed on Truckstop (end-of-day clear)", actor=ACTOR)
    return "gone"


def _archive(load_id) -> None:
    with session_scope() as db:
        load = db.get(Load, load_id)
        if load is not None and load.status == S.IGNORED:
            load.archived_at = utcnow()


def failed(db: Session, org_id, load_id, err) -> None:
    load = db.get(Load, load_id)
    name = load.internal_load_id if load else str(load_id)
    notify(db, org_id, "failed", "End-of-day clear: a load could not be removed",
           f"{name} is still live on Truckstop: {err}"[:500], load_id=load_id, dedupe_key=f"clearfail:{load_id}")
