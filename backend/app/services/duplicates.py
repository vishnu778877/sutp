"""Load-level duplicate detection (email-level is enforced by DB unique constraints on Gmail message ids).

exact     -> same customer ref + route + pickup date + equipment as an existing live load: DUPLICATE_DETECTED
uncertain -> same route+date (or same customer ref) but other identifying data differs/is absent: human review
"""
from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..fields import LoadStatus as S
from ..models import Load
from .load_repo import to_flat, route_key, compute_fingerprint

LIVE_STATUSES = [x for x in (S.EXTRACTION_COMPLETED, S.VALIDATION_IN_PROGRESS, S.NEEDS_HUMAN_REVIEW, S.READY_TO_POST,
                             S.POSTING_IN_PROGRESS, S.POSTED_SUCCESSFULLY, S.POSTING_FAILED, S.RETRY_PENDING)]


@dataclass
class DuplicateResult:
    kind: str  # none | exact | uncertain
    other: Load | None = None
    reason: str = ""


def check_duplicate(db: Session, load: Load, rules: dict) -> DuplicateResult:
    cfg = rules.get("duplicate_detection", {})
    if not cfg.get("enabled", True):
        return DuplicateResult("none")
    flat = to_flat(load)
    fp = compute_fingerprint(flat)
    base = select(Load).where(Load.org_id == load.org_id, Load.id != load.id, Load.status.in_(LIVE_STATUSES),
                              Load.created_at <= load.created_at)
    if fp:
        other = db.scalar(base.where(Load.fingerprint == fp).order_by(Load.created_at).limit(1))
        if other:
            return DuplicateResult("exact", other, f"Matches {other.internal_load_id} (same reference, route, date, equipment).")
    ref = (flat.get("customer_load_reference") or "").strip()
    rk = route_key(flat)
    candidates = []
    if ref:
        candidates += list(db.scalars(base.where(Load.customer_load_reference == ref).limit(5)))
    if rk:
        for other in db.scalars(base.where(Load.fingerprint.is_not(None), Load.org_id == load.org_id).limit(500)):
            if other in candidates:
                continue
            if route_key(to_flat(other)) == rk:
                candidates.append(other)
                break
    if candidates:
        o = candidates[0]
        return DuplicateResult("uncertain", o, f"Possible duplicate or update of {o.internal_load_id} (partial match); please confirm.")
    return DuplicateResult("none")
