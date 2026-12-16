"""Erase all load data of an organization from the platform (Settings > Data): loads and their details, posting
history, load activity entries and load notifications. Emails, customers, rules, posting policy and integrations are
kept, and load numbers keep counting up (a Truckstop load number is never reused).

A load still live on Truckstop is never erased while it is live (the app could no longer edit or delete it there):
with remove_live it is removed from Truckstop first (reason Expired), otherwise it is kept."""
import logging
from sqlalchemy import delete, false, func, select, true
from ..db import session_scope
from ..models import (ActivityLog, BackgroundJob, Load, LoadExtractionResult, Notification, TruckstopApiRequest,
                      TruckstopPostedLoad)
from .activity import log_activity, notify

log = logging.getLogger(__name__)
LOAD_JOBS = ("post_load", "validate_load", "update_rate", "clear_posted")


def _live_ids(db, org_id) -> list:
    return list(db.scalars(select(TruckstopPostedLoad.load_id).where(TruckstopPostedLoad.org_id == org_id,
                                                                     TruckstopPostedLoad.deleted_at.is_(None))))


def preview(db, org_id) -> dict:
    return {"loads": db.scalar(select(func.count()).select_from(Load).where(Load.org_id == org_id)) or 0,
            "live_on_truckstop": len(_live_ids(db, org_id))}


def erase_all(org_id, remove_live: bool, actor: str, only: list | None = None) -> dict:
    """Worker job. Returns counts. `only`: erase just these loads (the dashboard is not reset)."""
    from . import daily_clear
    removed, failed = 0, []
    if remove_live:
        with session_scope() as db:
            live = _live_ids(db, org_id)
        for lid in live:
            try:
                daily_clear.clear_one(org_id, lid)
                removed += 1
            except Exception as e:  # stays live on Truckstop, so it is kept here too
                log.warning("erase: could not remove %s from Truckstop: %s", lid, e)
                failed.append(lid)
    with session_scope() as db:
        keep = set(_live_ids(db, org_id))  # still live (not removed, or removal failed): never erased
        gone = select(Load.id).where(Load.org_id == org_id, Load.id.not_in(keep) if keep else true(),
                                     Load.id.in_(only) if only is not None else true())
        ids = [str(i) for i in db.scalars(gone)]
        n_jobs = 0 if only is not None else db.execute(delete(BackgroundJob).where(
            BackgroundJob.org_id == org_id, BackgroundJob.job_type.in_(LOAD_JOBS), BackgroundJob.status != "RUNNING")).rowcount
        n_act = db.execute(delete(ActivityLog).where(ActivityLog.org_id == org_id, ActivityLog.entity_type == "load",
                                                     ActivityLog.entity_id.in_(ids))).rowcount if ids else 0
        n_notif = db.execute(delete(Notification).where(Notification.org_id == org_id, Notification.load_id.in_(gone))).rowcount
        orphan = (lambda col: col.is_(None)) if only is None else (lambda col: false())
        db.execute(delete(TruckstopApiRequest).where(TruckstopApiRequest.org_id == org_id,
                                                     (TruckstopApiRequest.load_id.in_(gone)) | orphan(TruckstopApiRequest.load_id)))
        db.execute(delete(LoadExtractionResult).where(LoadExtractionResult.org_id == org_id,
                                                      (LoadExtractionResult.load_id.in_(gone)) | orphan(LoadExtractionResult.load_id)))
        n_loads = db.execute(delete(Load).where(Load.id.in_(gone))).rowcount
        out = {"loads_erased": n_loads, "removed_from_truckstop": removed, "kept_live": len(keep),
               "activity_entries": n_act, "notifications": n_notif, "jobs": n_jobs}
        msg = f"All load data erased: {n_loads} load(s)" + (f", {removed} removed from Truckstop first" if removed else "")
        if keep:
            msg += f". {len(keep)} load(s) still live on Truckstop were kept"
        if only is None:  # a clean start: the dashboard counts from now, old notifications are cleared
            from ..models import utcnow
            from .rules import save_rules
            save_rules(db, org_id, {"dashboard_since": utcnow().isoformat()})
            db.execute(delete(Notification).where(Notification.org_id == org_id))
        log_activity(db, org_id, "loads_erased", "organization", str(org_id), msg, actor=actor, meta=out)
        notify(db, org_id, "integration", "Load data erased", msg, dedupe_key=None)
    return out
