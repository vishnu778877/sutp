from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..db import get_db
from ..fields import LoadStatus as S
from ..models import ActivityLog, GmailMessage, Load, Notification
from ..services.gmail import service as gmail
from ..services.truckstop import service as ts
from .deps import Ctx, current_ctx
from .loads import items_for

router = APIRouter(tags=["dashboard"])
PROCESSING = [S.EMAIL_RECEIVED, S.PROCESSING, S.EXTRACTION_COMPLETED, S.VALIDATION_IN_PROGRESS, S.READY_TO_POST,
              S.POSTING_IN_PROGRESS]


def activity_dict(x: ActivityLog) -> dict:
    return {"id": str(x.id), "created_at": x.created_at, "actor": x.actor, "action": x.action, "entity_type": x.entity_type,
            "entity_id": x.entity_id, "message": x.message, "metadata": x.meta}


@router.get("/dashboard/summary")
def summary(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    org = ctx.org_id
    from ..services.rules import get_rules
    start = get_rules(db, org).get("dashboard_since")  # set by "Erase all load data": a clean dashboard from then on
    start = datetime.fromisoformat(start) if start else datetime(2000, 1, 1, tzinfo=timezone.utc)
    counts = dict(db.execute(select(Load.status, func.count()).where(Load.org_id == org).group_by(Load.status)).all())
    total_emails = db.scalar(select(func.count()).select_from(GmailMessage).where(GmailMessage.org_id == org,
                                                                                  GmailMessage.created_at >= start))
    processed = db.scalar(select(func.count()).select_from(GmailMessage).where(
        GmailMessage.org_id == org, GmailMessage.created_at >= start, GmailMessage.status.in_(["PROCESSED", "IGNORED"])))
    posted, failed = counts.get(S.POSTED_SUCCESSFULLY, 0), counts.get(S.POSTING_FAILED, 0)
    review = counts.get(S.NEEDS_HUMAN_REVIEW, 0)
    extracted = sum(counts.values())
    attempted = posted + failed
    kpis = {"total_emails_received": total_emails, "emails_processed": processed, "loads_extracted": extracted,
            "successfully_posted": posted, "needs_human_review": review, "posting_failed": failed,
            "duplicate_loads": counts.get(S.DUPLICATE_DETECTED, 0),
            "currently_processing": sum(counts.get(x, 0) for x in PROCESSING) + counts.get(S.RETRY_PENDING, 0)}
    since = datetime.now(timezone.utc).date() - timedelta(days=13)
    day = func.date(Load.created_at)
    rows = db.execute(select(day, Load.status, func.count()).where(Load.org_id == org, day >= since).group_by(day, Load.status)).all()
    by_day = {(since + timedelta(days=i)).isoformat(): {"date": (since + timedelta(days=i)).isoformat(), "extracted": 0, "posted": 0,
                                                       "review": 0, "failed": 0} for i in range(14)}
    for d, st, n in rows:
        e = by_day.get(d.isoformat())
        if e:
            e["extracted"] += n
            e["posted"] += n if st == S.POSTED_SUCCESSFULLY else 0
            e["review"] += n if st == S.NEEDS_HUMAN_REVIEW else 0
            e["failed"] += n if st == S.POSTING_FAILED else 0

    def recent(status_list):
        return items_for(db, list(db.scalars(select(Load).where(Load.org_id == org, Load.status.in_(status_list))
                                             .order_by(Load.updated_at.desc()).limit(6))))
    acct = gmail.get_account(db, org)
    integ = ts.get_integration(db, org)
    h = ts.health(db, org)
    acts = db.scalars(select(ActivityLog).where(ActivityLog.org_id == org, ActivityLog.created_at >= start).order_by(ActivityLog.created_at.desc()).limit(15)).all()
    return {"kpis": kpis,
            "posting_success_rate": (posted / attempted) if attempted else None,
            "exception_rate": ((review + failed) / extracted) if extracted else None,
            "overview": list(by_day.values()), "recent_posted": recent([S.POSTED_SUCCESSFULLY]),
            "recent_review": recent([S.NEEDS_HUMAN_REVIEW]), "recent_failed": recent([S.POSTING_FAILED, S.RETRY_PENDING]),
            "gmail": {"status": acct.status if acct else "DISCONNECTED", "account_email": acct.email if acct else None,
                      "last_sync_at": _last_sync(db, acct)},
            "truckstop": {"status": h["auth_status"], "environment": integ.environment if integ else None, "health": h["health"]},
            "recent_activity": [activity_dict(a) for a in acts]}


def _last_sync(db, acct):
    if not acct:
        return None
    from ..models import GmailSyncState
    st = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == acct.id))
    return st.last_sync_at if st else None


@router.get("/activity")
def activity(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), entity_type: str | None = None,
             q: str | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    stmt = select(ActivityLog).where(ActivityLog.org_id == ctx.org_id)
    if entity_type:
        stmt = stmt.where(ActivityLog.entity_type == entity_type)
    if q:
        stmt = stmt.where(ActivityLog.message.ilike(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(ActivityLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [activity_dict(a) for a in rows], "total": total}


@router.get("/notifications")
def notifications(unread: bool = False, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    stmt = select(Notification).where(Notification.org_id == ctx.org_id)
    if unread:
        stmt = stmt.where(Notification.read.is_(False))
    rows = db.scalars(stmt.order_by(Notification.created_at.desc()).limit(50)).all()
    cnt = db.scalar(select(func.count()).select_from(Notification).where(Notification.org_id == ctx.org_id, Notification.read.is_(False)))
    return {"items": [{"id": str(n.id), "created_at": n.created_at, "kind": n.kind, "title": n.title, "message": n.message,
                       "load_id": str(n.load_id) if n.load_id else None, "read": n.read} for n in rows], "unread_count": cnt}


@router.post("/notifications/read-all")
def read_all(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    for n in db.scalars(select(Notification).where(Notification.org_id == ctx.org_id, Notification.read.is_(False))):
        n.read = True
    return {"ok": True}


@router.post("/notifications/{nid}/read")
def read_one(nid: str, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    n = db.scalar(select(Notification).where(Notification.id == nid, Notification.org_id == ctx.org_id))
    if n:
        n.read = True
    return {"ok": True}
