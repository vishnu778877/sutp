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
from ..models import AutomationRule, Load, OrganizationMember, TruckstopPostedLoad, utcnow
from ..state_machine import transition
from .activity import log_activity, notify
from .jobs import enqueue

log = logging.getLogger(__name__)

# include_manual: also remove loads posted on Truckstop by hand (not through this app) under the same account
DEFAULTS = {"enabled": False, "time": "15:30", "timezone": "America/Phoenix", "include_manual": True}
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
        if cfg.get("include_manual", True):
            enqueue(db, "clear_manual", {"cutoff": cut.isoformat(), "day": day}, org_id=row.org_id,
                    dedupe_key=f"clearmanual:{row.org_id}:{day}", max_attempts=3)
        # tidy the Loads list: ignored and duplicate loads from before the cutoff are archived too (kept, searchable)
        tidied = db.execute(update(Load).where(Load.org_id == row.org_id, Load.archived_at.is_(None),
                                               Load.status.in_([S.IGNORED, S.DUPLICATE_DETECTED]), Load.updated_at < cut)
                            .values(archived_at=now).execution_options(synchronize_session=False)).rowcount
        # the board is cleared, so everyone's numbers start over tomorrow: Chris 22001, Ben 11001 ...
        db.execute(update(OrganizationMember).where(OrganizationMember.org_id == row.org_id).values(load_seq=0)
                   .execution_options(synchronize_session=False))
        log_activity(db, row.org_id, "daily_clear_started", "rules", None,
                     f"End-of-day clear ({cfg['time']} {cfg['timezone']}): removing {len(rows)} load(s) from Truckstop, "
                     f"archiving {tidied} ignored/duplicate load(s); load numbers start over at 01",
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


def _created(item) -> datetime | None:
    raw = item.get("createDateTime") or item.get("createdDateTime")
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)  # Truckstop sends UTC without an offset


def clear_manual(org_id, cutoff_iso: str) -> dict:
    """Worker job: remove loads posted on Truckstop by hand (they are not in this app) that were created before the
    cutoff. Loads this app posted (for any organization) are handled by clear_one and skipped here."""
    from .truckstop import service as ts_service
    from .truckstop.client import TruckstopError
    cut = datetime.fromisoformat(cutoff_iso)
    with session_scope() as db:
        client = ts_service.get_client(db, org_id)
        # every organization's postings (organizations can share one Truckstop account): only true hand-posted loads go
        ours = set(db.scalars(select(TruckstopPostedLoad.truckstop_load_id)))
    items, page = [], 1
    while page <= 50:
        body = client.search_loads(page=page, page_size=100).body or {}
        items += body.get("data") or []
        if page >= ((body.get("pagination") or {}).get("totalPages") or 1):
            break
        page += 1
    removed, failed = [], []
    for it in items:
        guid = it.get("loadId") or it.get("id")
        state = (it.get("loadState") or {}).get("loadStateDescription") if isinstance(it.get("loadState"), dict) else it.get("loadState")
        created = _created(it)
        if not guid or guid in ours or str(state or "").lower() != "posted" or created is None or created >= cut:
            continue
        stops = it.get("loadStops") or [{}]
        where = lambda s: ", ".join(x for x in ((s.get("location") or {}).get("city"), (s.get("location") or {}).get("state")) if x)
        label = f"{where(stops[0]) or '?'} to {where(stops[-1]) or '?'}"
        try:
            client.delete_load(guid, REASON, COMMENT)
            removed.append(label)
        except TruckstopError as e:
            if e.status != 404:
                failed.append(f"{label}: {e}")
    with session_scope() as db:
        if removed or failed:
            log_activity(db, org_id, "daily_clear_manual", "organization", str(org_id),
                         f"End-of-day clear: removed {len(removed)} load(s) posted by hand on Truckstop"
                         + (f"; {len(failed)} could not be removed" if failed else ""), actor=ACTOR,
                         meta={"removed": removed[:200], "failed": failed[:50]})
        if failed:
            notify(db, org_id, "failed", "End-of-day clear: some hand-posted loads are still on Truckstop",
                   "; ".join(failed)[:500], dedupe_key=f"clearmanualfail:{cutoff_iso}")
    return {"removed": len(removed), "failed": len(failed)}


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
