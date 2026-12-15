"""Load-level duplicate detection (email-level is enforced by DB unique constraints on Gmail message ids).

exact     -> same customer ref + route + pickup date + equipment as an existing live load: DUPLICATE_DETECTED
uncertain -> same route+date (or same customer ref) but other identifying data differs/is absent: human review
"""
from dataclasses import dataclass
from sqlalchemy import or_, select
from ..timeutil import business_today
from sqlalchemy.orm import Session
from ..fields import LoadStatus as S
from ..models import Load, TruckstopIntegration
from ..security import decrypt
from .load_repo import to_flat, route_key, compute_fingerprint

LIVE_STATUSES = [x for x in (S.EXTRACTION_COMPLETED, S.VALIDATION_IN_PROGRESS, S.NEEDS_HUMAN_REVIEW, S.READY_TO_POST,
                             S.POSTING_IN_PROGRESS, S.POSTED_SUCCESSFULLY, S.POSTING_FAILED, S.RETRY_PENDING)]


@dataclass
class DuplicateResult:
    kind: str  # none | exact | uncertain
    other: Load | None = None
    reason: str = ""


def _account_key(integ: TruckstopIntegration) -> tuple | None:
    try:
        user = decrypt(integ.username_enc) if integ.username_enc else None
        client = decrypt(integ.client_id_enc) if integ.client_id_enc else None
    except Exception:
        return None
    if not user or integ.environment == "mock":
        return None
    return integ.environment, user.strip().lower(), (client or "").strip()


def sharing_orgs(db: Session, org_id) -> list:
    """This organization plus every other one that posts with the same Truckstop account (same environment, user and
    client): the same email reaching two of their mailboxes must still be posted only once."""
    integs = list(db.scalars(select(TruckstopIntegration)))
    mine = next((i for i in integs if i.org_id == org_id), None)
    key = _account_key(mine) if mine else None
    if key is None:
        return [org_id]
    return [org_id] + [i.org_id for i in integs if i.org_id != org_id and _account_key(i) == key]


def _label(other: Load, org_id) -> str:
    return other.internal_load_id if other.org_id == org_id else f"{other.internal_load_id} in another mailbox on the same Truckstop account"


def check_duplicate(db: Session, load: Load, rules: dict) -> DuplicateResult:
    cfg = rules.get("duplicate_detection", {})
    if not cfg.get("enabled", True):
        return DuplicateResult("none")
    flat = to_flat(load)
    fp = compute_fingerprint(flat)
    orgs = sharing_orgs(db, load.org_id)
    base = select(Load).where(Load.org_id.in_(orgs), Load.id != load.id, Load.status.in_(LIVE_STATUSES),
                              Load.created_at <= load.created_at)
    if fp:
        for other in db.scalars(base.where(Load.fingerprint == fp).order_by(Load.created_at).limit(10)):
            if other.message_id is not None and other.message_id == load.message_id:
                continue  # rows of one list on the same lane (even identical ones, "x3") are separate trucks
            return DuplicateResult("exact", other, f"Matches {_label(other, load.org_id)} (same reference, route, date, equipment).")
    ref = (flat.get("customer_load_reference") or "").strip()
    rk = route_key(flat)
    today = business_today()
    candidates = []
    if ref:
        for other in db.scalars(base.where(Load.customer_load_reference == ref).order_by(Load.created_at.desc()).limit(5)):
            if other.message_id is not None and other.message_id == load.message_id:
                continue  # one email listing several trucks under one order number
            of = to_flat(other)
            if not _same_lane(flat, of):
                candidates.append(other)  # same booking number on another lane: a person decides
                continue
            if of.get("pickup_date") and (of.get("pickup_date") == flat.get("pickup_date") or of["pickup_date"] >= today.isoformat()):
                return DuplicateResult("exact", other, f"Same booking/reference number {ref} and lane as "
                                                       f"{_label(other, load.org_id)}, which is still live.")
            # same booking on a daily list, but the earlier posting's pickup date has passed: a fresh re-list, post it
    if rk:
        sibling_ok = or_(Load.message_id.is_(None), Load.message_id != load.message_id)  # rows of one email = several trucks
        for other in db.scalars(base.where(Load.fingerprint.is_not(None), sibling_ok)
                                .order_by(Load.created_at.desc()).limit(500)):
            if other in candidates:
                continue
            of = to_flat(other)
            if route_key(of) != rk:
                continue
            oref = (of.get("customer_load_reference") or "").strip()
            if ref and oref and oref.lower() != ref.lower():
                continue  # different booking numbers: different loads on the same lane (e.g. bookings 400101 / 400102 / 400103)
            candidates.append(other)
            break
    if candidates:
        o = candidates[0]
        return DuplicateResult("uncertain", o, f"Possible duplicate or update of {_label(o, load.org_id)} (partial match); please confirm.")
    return DuplicateResult("none")


def _same_lane(a: dict, b: dict) -> bool:
    keys = ("pickup_city", "pickup_state", "delivery_city", "delivery_state")
    return all(str(a.get(k) or "").strip().lower() == str(b.get(k) or "").strip().lower() for k in keys)
