import math
import re
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session
from ..db import get_db
from ..fields import FIELDS, LoadStatus as S
from ..models import (ActivityLog, BackgroundJob, GmailAttachment, GmailMessage, Load, LoadDimension, LoadRate, LoadStop,
                      ConnectedEmailAccount, OrganizationMember, TruckstopPostedLoad, TruckstopPostingAttempt, User)
from ..services import orchestrator as orch
from ..services.activity import log_activity
from ..services.documents import get_storage
from ..services.load_repo import field_meta, load_by_id, to_flat
from ..services.rules import get_rules
from ..services.truckstop import service as ts_service
from ..services.truckstop.client import TruckstopError
from ..services.truckstop.mapping import truckstop_load_number
from ..services.truckstop.numbers import member_series, number_for, series_of
from .deps import Ctx, admin_ctx, current_ctx, member_ctx, own_loads

router = APIRouter(tags=["loads"])


def _pickup(l):  # helper accessors on loaded stops
    return next((s for s in l.stops if s.stop_type == "pickup"), None)


def _delivery(l):
    return next((s for s in l.stops if s.stop_type == "delivery"), None)


def _place(s):
    if s is None or not s.city:
        return None
    return f"{s.city}, {s.state}" if s.state else s.city


def _posted_rate(payload: dict | None) -> float | None:
    ra = (payload or {}).get("rateAttributes") or {}
    amt = (ra.get("postedAllInRate") or {}).get("amount")
    return float(amt) if amt is not None else None


def list_item(l: Load, posted: dict, issue_counts: dict, mapping_cfg: dict | None = None, series: int | None = None,
              people: dict | None = None, names: dict | None = None) -> dict:
    p, d = _pickup(l), _delivery(l)
    rate = l.rate.all_in_rate if l.rate and l.rate.all_in_rate is not None else (l.rate.offered_rate if l.rate else None)
    row = posted.get(l.id)
    return {"id": str(l.id), "internal_load_id": l.internal_load_id,
            "email_subject": l.message.subject if l.message else None, "sender": l.message.sender if l.message else None,
            "archived": l.archived_at is not None,
            "origin": _place(p), "destination": _place(d), "pickup_date": p.stop_date if p else None,
            "equipment": l.equipment_type, "weight": float(l.dimensions.weight_lbs) if l.dimensions and l.dimensions.weight_lbs is not None else None,
            "rate": float(rate) if rate is not None else None, "extraction_status": l.extraction_status, "status": l.status,
            "customer_rate": float(rate) if rate is not None else None,
            "posted_rate": _posted_rate(row.payload) if row is not None else None,
            "customer_reference": l.customer_load_reference,
            "truckstop_number": ((row.payload or {}).get("loadNumber") if row is not None else None)
                                or number_for(l, mapping_cfg, series, people or {}),
            "owner": (names or {}).get(l.owner_user_id),
            "truckstop_load_id": row.truckstop_load_id if row is not None else None,
            "received_at": (l.message.received_at if l.message else l.created_at), "issue_count": issue_counts.get(l.id, 0)}


def items_for(db: Session, loads: list[Load]) -> list[dict]:
    if not loads:
        return []
    ids = [l.id for l in loads]
    posted = {r.load_id: r for r in db.scalars(
        select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id.in_(ids), TruckstopPostedLoad.deleted_at.is_(None)))}
    counts = {}
    for l in loads:
        if l.status in (S.NEEDS_HUMAN_REVIEW, S.DUPLICATE_DETECTED, S.POSTING_FAILED):
            v = orch.latest_validation(db, l)
            counts[l.id] = len([i for i in (v.issues if v else []) if i["severity"] == "error"])
    integ = ts_service.get_integration(db, loads[0].org_id)
    cfg = integ.mapping_config if integ else None
    series = series_of(db, loads[0].org_id)
    people = member_series(db, loads[0].org_id)
    owners = {l.owner_user_id for l in loads if l.owner_user_id}
    names = {u.id: (u.full_name or u.email) for u in db.scalars(select(User).where(User.id.in_(owners)))} if owners else {}
    return [list_item(l, posted, counts, cfg, series, people, names) for l in loads]


@router.get("/loads/field-schema")
def field_schema(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    from ..fields import HARD_REQUIRED
    req = set(get_rules(db, ctx.org_id).get("required_fields", [])) | set(HARD_REQUIRED)
    return [{"key": f.key, "label": f.label, "group": f.group, "type": f.type, "required_for_truckstop": f.key in req} for f in FIELDS]


@router.get("/loads/filters")
def filters(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    eq = db.scalars(own_loads(select(Load.equipment_type).where(Load.org_id == ctx.org_id, Load.equipment_type.is_not(None)), ctx)
                    .distinct().order_by(Load.equipment_type)).all()
    owners = []
    if ctx.sees_all:  # admins can show one person's loads
        owners = [{"id": str(u.id), "name": u.full_name or u.email, "series": m.load_series}
                  for u, m in db.execute(select(User, OrganizationMember).join(OrganizationMember, OrganizationMember.user_id == User.id)
                                         .where(OrganizationMember.org_id == ctx.org_id, OrganizationMember.load_series.is_not(None))
                                         .order_by(OrganizationMember.load_series))]
    return {"equipment": list(eq), "owners": owners}


@router.get("/loads")
def list_loads(statuses: str = "", q: str = "", sort: str = "received_at", order: str = "desc", page: int = Query(1, ge=1),
               page_size: int = Query(25, ge=1, le=200), date_from: str | None = None, date_to: str | None = None,
               equipment: str | None = None, origin: str | None = None, destination: str | None = None,
               archived: str = "", owner: str | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    """archived: '' = hide archived loads unless searching (a caller's load must always be found), 'only', 'all'."""
    from sqlalchemy.orm import aliased
    P, D = aliased(LoadStop), aliased(LoadStop)
    stmt = (select(Load).outerjoin(GmailMessage, GmailMessage.id == Load.message_id)
            .outerjoin(P, (P.load_id == Load.id) & (P.stop_type == "pickup"))
            .outerjoin(D, (D.load_id == Load.id) & (D.stop_type == "delivery"))
            .where(Load.org_id == ctx.org_id))
    stmt = own_loads(stmt, ctx)
    if owner and ctx.sees_all:
        stmt = stmt.where(Load.owner_user_id == owner)
    sts = [x for x in statuses.split(",") if x]
    if sts:
        stmt = stmt.where(Load.status.in_(sts))
    q = q.strip()
    if archived == "only":
        stmt = stmt.where(Load.archived_at.is_not(None))
    elif archived != "all" and not q:
        stmt = stmt.where(Load.archived_at.is_(None))
    if q:
        like = f"%{q}%"
        conds = [Load.internal_load_id.ilike(like), GmailMessage.subject.ilike(like), GmailMessage.sender.ilike(like),
                 Load.customer_load_reference.ilike(like), P.city.ilike(like), D.city.ilike(like),
                 Load.id.in_(select(TruckstopPostedLoad.load_id).where(or_(
                     TruckstopPostedLoad.truckstop_load_id.ilike(like),
                     TruckstopPostedLoad.payload["loadNumber"].astext.ilike(like))))]
        own = internal_id_from_search(q)  # what carriers read on Truckstop: "B4B4-LD-000984", "LD984", "984"
        if own:
            conds.append(Load.internal_load_id == own)
        stmt = stmt.where(or_(*conds))
    recv = func.coalesce(GmailMessage.received_at, Load.created_at)
    try:
        if date_from:
            stmt = stmt.where(recv >= datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc))
        if date_to:
            stmt = stmt.where(recv < datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc) + timedelta(days=1))
    except ValueError:
        raise HTTPException(422, "date filters must be YYYY-MM-DD")
    if equipment:
        stmt = stmt.where(Load.equipment_type == equipment)
    if origin:
        stmt = stmt.where(or_(P.city.ilike(f"%{origin}%"), P.state.ilike(f"%{origin}%")))
    if destination:
        stmt = stmt.where(or_(D.city.ilike(f"%{destination}%"), D.state.ilike(f"%{destination}%")))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    col = {"received_at": recv, "pickup_date": P.stop_date, "status": Load.status, "internal_load_id": Load.internal_load_id,
           "equipment": Load.equipment_type}.get(sort, recv)
    stmt = stmt.order_by(col.asc() if order == "asc" else col.desc(), Load.id).offset((page - 1) * page_size).limit(page_size)
    loads = list(db.scalars(stmt).unique())
    return {"items": items_for(db, loads), "total": total, "page": page, "page_size": page_size}


LOOKUP_STATUSES = [S.POSTED_SUCCESSFULLY, S.READY_TO_POST, S.POSTING_IN_PROGRESS, S.RETRY_PENDING, S.POSTING_FAILED,
                   S.NEEDS_HUMAN_REVIEW, S.VALIDATION_IN_PROGRESS, S.EXTRACTION_COMPLETED]


@router.get("/loads/lookup")
def lookup_loads(q: str = "", ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    """Find ANY agent's load (Kent takes a carrier's call about Roy's load): by the number on Truckstop (66483), the
    customer's reference, or the origin/destination city. Read only, and only what a carrier may be told: route, dates,
    truck, weight, the rate posted on Truckstop and whose load it is. Never the customer, the email, the customer's
    rate or contacts. Ignored and duplicate loads are left out; at most 25 matches, live ones first."""
    from sqlalchemy.orm import aliased
    q = q.strip()
    if len(q) < 2:
        return {"items": []}
    P, D = aliased(LoadStop), aliased(LoadStop)
    like = f"%{q}%"
    posted_q = select(TruckstopPostedLoad.load_id).where(TruckstopPostedLoad.payload["loadNumber"].astext.ilike(like))
    conds = [Load.customer_load_reference.ilike(like), P.city.ilike(like), D.city.ilike(like), Load.id.in_(posted_q)]
    own = internal_id_from_search(q)
    if own:
        conds.append(Load.internal_load_id == own)
    if re.fullmatch(r"[A-Za-z]{2}", q):  # "TX": the state too
        conds += [P.state.ilike(q), D.state.ilike(q)]
    live = Load.status == S.POSTED_SUCCESSFULLY
    stmt = (select(Load).outerjoin(P, (P.load_id == Load.id) & (P.stop_type == "pickup"))
            .outerjoin(D, (D.load_id == Load.id) & (D.stop_type == "delivery"))
            .where(Load.org_id == ctx.org_id, Load.status.in_(LOOKUP_STATUSES), Load.archived_at.is_(None), or_(*conds))
            .order_by(live.desc(), Load.created_at.desc()).limit(25))
    loads = list(db.scalars(stmt).unique())
    if not loads:
        return {"items": []}
    out = []
    for l, it in zip(loads, items_for(db, loads)):
        p, d = _pickup(l), _delivery(l)
        out.append({
            "truckstop_number": it["truckstop_number"], "owner": it["owner"], "mine": l.owner_user_id == ctx.user.id,
            "customer_reference": l.customer_load_reference, "on_truckstop": l.status == S.POSTED_SUCCESSFULLY,
            "status": l.status, "origin": it["origin"], "origin_zip": p.zip if p else None,
            "destination": it["destination"], "destination_zip": d.zip if d else None,
            "pickup_date": p.stop_date if p else None, "delivery_date": d.stop_date if d else None,
            "equipment": l.equipment_type, "requirements": l.equipment_requirements, "weight": it["weight"],
            "length": float(l.dimensions.length) if l.dimensions and l.dimensions.length is not None else None,
            "commodity": l.commodity, "posted_rate": it["posted_rate"],
            "id": str(l.id) if (ctx.sees_all or l.owner_user_id == ctx.user.id) else None,  # open the full load: own only
        })
    return {"items": out}


def internal_id_from_search(q: str) -> str | None:
    """'B4B4-LD-000984' / 'LD-984' / 'ld984' -> 'LD-000984'. Short Truckstop numbers (1984) are found through the
    posted payload's loadNumber instead."""
    m = re.fullmatch(r"(?:[0-9A-Fa-f]{4}\s*-\s*)?LD\s*-?\s*0*(\d{1,9})", q.strip(), re.I)
    return f"LD-{int(m.group(1)):06d}" if m else None


def allowed_actions(db, ctx: Ctx, l: Load) -> list[str]:
    if ctx.role == "viewer":
        return []
    a = []
    if l.status not in (S.POSTED_SUCCESSFULLY, S.POSTING_IN_PROGRESS):
        a += ["edit", "revalidate"]
    if l.status in (S.POSTING_FAILED, S.RETRY_PENDING, S.READY_TO_POST):
        a.append("retry_post")
    if l.status in (S.NEEDS_HUMAN_REVIEW, S.POSTING_FAILED, S.DUPLICATE_DETECTED):
        a.append("ignore")
    if l.status in (S.DUPLICATE_DETECTED, S.NEEDS_HUMAN_REVIEW) and (l.duplicate_of_id or not l.duplicate_confirmed):
        a.append("confirm_not_duplicate")
    if l.status == S.POSTED_SUCCESSFULLY:
        a += ["edit", "update_on_truckstop", "delete_from_truckstop", "refresh", "boost"]
    return a


def detail(db: Session, ctx: Ctx, l: Load) -> dict:
    m = l.message
    v = orch.latest_validation(db, l)
    posted = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == l.id))
    attempts = db.scalars(select(TruckstopPostingAttempt).where(TruckstopPostingAttempt.load_id == l.id)
                          .order_by(TruckstopPostingAttempt.attempt_no)).all()
    acts = db.scalars(select(ActivityLog).where(ActivityLog.org_id == ctx.org_id, ActivityLog.entity_id == str(l.id))
                      .order_by(ActivityLog.created_at.desc()).limit(100)).all()
    return {
        "load": items_for(db, [l])[0], "fields": to_flat(l), "mailbox": _mailbox(db, l), "field_meta": field_meta(db, l),
        "issues": v.issues if v else [],
        "email": None if m is None else {
            "id": str(m.id), "gmail_message_id": m.gmail_message_id, "gmail_thread_id": m.gmail_thread_id, "sender": m.sender,
            "subject": m.subject, "received_at": m.received_at, "body_text": m.body_text, "classification": m.classification,
            "attachments": [{"id": str(a.id), "filename": a.filename, "mime_type": a.mime_type, "size_bytes": a.size_bytes,
                             "extraction_status": a.extraction_status} for a in m.attachments]},
        "posting_attempts": [{"id": str(a.id), "attempt_no": a.attempt_no, "status": a.status, "http_status": a.http_status,
                              "error_message": a.error_message, "started_at": a.started_at, "finished_at": a.finished_at,
                              "retry_at": a.retry_at} for a in attempts],
        "truckstop": {"truckstop_load_id": posted.truckstop_load_id if posted and not posted.deleted_at else None,
                      "state": posted.state if posted else None,
                      "payload": posted.payload if posted else (v.payload_snapshot if v else None),
                      "response": posted.response if posted else None, "posted_at": posted.posted_at if posted else None,
                      "environment": posted.environment if posted else None},
        "activity": [{"id": str(x.id), "created_at": x.created_at, "actor": x.actor, "action": x.action, "entity_type": x.entity_type,
                      "entity_id": x.entity_id, "message": x.message, "metadata": x.meta} for x in acts],
        "allowed_actions": allowed_actions(db, ctx, l),
    }


def _mailbox(db, l: Load) -> dict | None:
    """Which mailbox (and person) the load's email arrived in."""
    if l.message is None:
        return None
    acct = db.get(ConnectedEmailAccount, l.message.account_id)
    who = db.get(User, l.owner_user_id) if l.owner_user_id else None
    return {"email": acct.email if acct else None, "owner": (who.full_name or who.email) if who else None}


def visible(ctx, l: Load | None) -> bool:
    return l is not None and (ctx.sees_all or l.owner_user_id == ctx.user.id)


def _get(db, ctx, load_id) -> Load:
    l = load_by_id(db, ctx.org_id, load_id)
    if not visible(ctx, l):
        raise HTTPException(404, "Load not found")
    return l


# ---- Settings > Data: erase all load data of the organization (emails, customers, rules, policy are kept)
class EraseBody(BaseModel):
    confirm: str
    remove_live: bool = True


@router.get("/data/loads")
def erase_preview(ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    from ..services import erase
    pending = db.scalar(select(func.count()).select_from(BackgroundJob).where(
        BackgroundJob.org_id == ctx.org_id, BackgroundJob.job_type == "erase_loads", BackgroundJob.status.in_(["PENDING", "RUNNING"])))
    return {**erase.preview(db, ctx.org_id), "erasing": bool(pending)}


@router.post("/data/loads/erase")
def erase_all_loads(body: EraseBody, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    if body.confirm.strip().upper() != "ERASE":
        raise HTTPException(422, 'Type ERASE to confirm')
    from ..services.jobs import enqueue
    job = enqueue(db, "erase_loads", {"remove_live": body.remove_live, "actor": ctx.actor}, org_id=ctx.org_id,
                  dedupe_key=f"erase:{ctx.org_id}", max_attempts=2)
    if job is None:
        raise HTTPException(409, "An erase is already running")
    log_activity(db, ctx.org_id, "loads_erase_requested", "organization", str(ctx.org_id),
                 "Erase of all load data requested" + (" (live loads removed from Truckstop first)" if body.remove_live else ""),
                 actor=ctx.actor)
    return {"ok": True}


@router.get("/loads/{load_id}")
def get_load(load_id: str, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    return detail(db, ctx, _get(db, ctx, load_id))


class FieldsIn(BaseModel):
    fields: dict
    confirm_not_duplicate: bool = False


def _commit_and_refresh(db, ctx, load_id):
    db.commit()
    db.expire_all()
    return detail(db, ctx, _get(db, ctx, load_id))


@router.patch("/loads/{load_id}/fields")
def patch_fields(load_id: str, body: FieldsIn, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    l = load_by_id(db, ctx.org_id, load_id, for_update=True)
    if not visible(ctx, l):
        raise HTTPException(404, "Load not found")
    if l.status == S.POSTED_SUCCESSFULLY:  # live on Truckstop: the change is sent there (PUT) and saved only if accepted
        db.commit()
        try:
            _ts_call(lambda: orch.update_posted(ctx.org_id, l.id, body.fields, ctx.actor))
        except orch.UpdateRejected as e:
            raise HTTPException(422, str(e))
        return _commit_and_refresh(db, ctx, load_id)
    if l.status == S.POSTING_IN_PROGRESS:
        raise HTTPException(409, f"Load is {l.status}; it cannot be edited")
    try:
        orch.apply_user_edits(db, l, body.fields, ctx.actor)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if body.confirm_not_duplicate:
        l.duplicate_confirmed = True
    db.commit()
    orch.revalidate_and_post(ctx.org_id, l.id, actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/revalidate")
def revalidate(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    _get(db, ctx, load_id)
    db.commit()
    orch.revalidate_and_post(ctx.org_id, load_id, actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/confirm-not-duplicate")
def confirm_not_duplicate(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    l = _get(db, ctx, load_id)
    l.duplicate_confirmed = True
    log_activity(db, ctx.org_id, "duplicate_dismissed", "load", str(l.id), f"{l.internal_load_id} confirmed as not a duplicate",
                 actor=ctx.actor)
    db.commit()
    orch.revalidate_and_post(ctx.org_id, load_id, actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/retry-post")
def retry_post(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    l = _get(db, ctx, load_id)
    if l.status not in (S.POSTING_FAILED, S.RETRY_PENDING, S.READY_TO_POST):
        raise HTTPException(409, f"Cannot retry a load in status {l.status}")
    l.retry_count = 0
    db.commit()
    orch.revalidate_and_post(ctx.org_id, load_id, actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/ignore")
def ignore(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    from ..state_machine import InvalidTransition, transition
    l = load_by_id(db, ctx.org_id, load_id, for_update=True)
    if not visible(ctx, l):
        raise HTTPException(404, "Load not found")
    try:
        transition(db, l, S.IGNORED, actor=ctx.actor, reason="ignored by user")
    except InvalidTransition as e:
        raise HTTPException(409, str(e))
    return _commit_and_refresh(db, ctx, load_id)


class DeleteIn(BaseModel):
    reason: str = "0"  # Truckstop reason code (orchestrator.DELETE_REASONS); 2 = Cancelled
    comment: str = ""


def _ts_call(fn):
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        if isinstance(e, orch.UpdateRejected):
            raise
        raise HTTPException(422, str(e))
    except TruckstopError as e:
        raise HTTPException(502, f"Truckstop: {e}")


@router.post("/loads/{load_id}/truckstop/delete")
def ts_delete(load_id: str, body: DeleteIn, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    _get(db, ctx, load_id)
    db.commit()
    _ts_call(lambda: orch.delete_posted(ctx.org_id, load_id, body.reason, body.comment, ctx.actor))
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/truckstop/refresh")
def ts_refresh(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    _get(db, ctx, load_id)
    guid = _ts_call(lambda: orch.posted_guid(db, ctx.org_id, load_id))
    client = ts_service.get_client(db, ctx.org_id)
    _ts_call(lambda: client.refresh_loads([guid]))
    log_activity(db, ctx.org_id, "truckstop_refresh", "load", load_id, "Load refreshed on Truckstop", actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.post("/loads/{load_id}/truckstop/boost")
def ts_boost(load_id: str, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    _get(db, ctx, load_id)
    guid = _ts_call(lambda: orch.posted_guid(db, ctx.org_id, load_id))
    client = ts_service.get_client(db, ctx.org_id)
    _ts_call(lambda: client.boost_load(guid))
    log_activity(db, ctx.org_id, "truckstop_boost", "load", load_id, "Load boosted on Truckstop (30 min)", actor=ctx.actor)
    return _commit_and_refresh(db, ctx, load_id)


@router.get("/attachments/{att_id}/download")
def download(att_id: str, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    a = db.scalar(select(GmailAttachment).where(GmailAttachment.id == att_id, GmailAttachment.org_id == ctx.org_id))
    if a is not None and not ctx.sees_all:  # a user may open attachments of emails in their own mailbox only
        mine = db.scalar(select(ConnectedEmailAccount.user_id).join(GmailMessage, GmailMessage.account_id == ConnectedEmailAccount.id)
                         .where(GmailMessage.id == a.message_id))
        if mine != ctx.user.id:
            a = None
    if a is None or not a.storage_key:
        raise HTTPException(404, "Attachment not available")
    safe = a.filename.replace('"', "")
    return Response(get_storage().get(a.storage_key), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{safe}"', "X-Content-Type-Options": "nosniff"})
