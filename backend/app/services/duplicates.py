"""Load-level duplicate detection (email-level is enforced by DB unique constraints on Gmail message ids).

exact     -> same customer ref + route + pickup date + equipment as an existing live load: DUPLICATE_DETECTED
update    -> the same live load sent again with a new rate: DUPLICATE_DETECTED, and the live load takes the new rate
uncertain -> same route+date (or same customer ref) but other identifying data differs/is absent: human review

Standing lists (a customer re-sending "Loads to MOVE" every hour, with no dates or booking numbers) are matched on
customer + lane + trailer: a pickup date our own rules filled in ("today before noon, else tomorrow") does not make a
re-sent load a new one.
"""
from dataclasses import dataclass
from sqlalchemy import or_, select
from ..timeutil import business_today
from sqlalchemy.orm import Session
from ..fields import LoadStatus as S
from ..models import Load, LoadFieldSource, TruckstopIntegration
from ..security import decrypt
from .load_repo import to_flat, route_key, compute_fingerprint, equipment_key

LIVE_STATUSES = [x for x in (S.EXTRACTION_COMPLETED, S.VALIDATION_IN_PROGRESS, S.NEEDS_HUMAN_REVIEW, S.READY_TO_POST,
                             S.POSTING_IN_PROGRESS, S.POSTED_SUCCESSFULLY, S.POSTING_FAILED, S.RETRY_PENDING)]
# a pickup date that came from our own rules, not from the email
FILLED_DATE_SOURCES = {"customer_profile", "policy_rule", "ready_date_rule"}
WEIGHT_TOLERANCE = 0.02  # 47,800 vs 47,700 lbs on a re-sent list is the same load


@dataclass
class DuplicateResult:
    kind: str  # none | exact | update | uncertain
    other: Load | None = None
    reason: str = ""
    new_rate: float | None = None
    old_rate: float | None = None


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


def _rate(flat: dict) -> float | None:
    v = flat.get("rate")
    return float(v) if v not in (None, "") else None


def _match(load: Load, other: Load, flat: dict, of: dict, reason: str) -> DuplicateResult:
    """An existing live load is the same load: a plain duplicate, or (customer's rate changed) an update of it."""
    new, old = _rate(flat), _rate(of)
    if new is not None and old is not None and abs(new - old) >= 0.01 and other.status not in (S.POSTING_IN_PROGRESS,):
        return DuplicateResult("update", other, f"{reason} The customer's rate changed from ${old:,.2f} to ${new:,.2f}: "
                                                f"{_label(other, load.org_id)} takes the new rate.", new_rate=new, old_rate=old)
    return DuplicateResult("exact", other, reason)


def _date_filled(db: Session, load: Load) -> bool:
    src = db.scalar(select(LoadFieldSource.source).where(LoadFieldSource.load_id == load.id,
                                                         LoadFieldSource.field_key == "pickup_date"))
    return src in FILLED_DATE_SOURCES


def _claimed_by_sibling(db: Session, load: Load, other: Load) -> bool:
    """Another row of this same email was already matched to `other` (the list now has two trucks on the lane)."""
    if load.message_id is None:
        return False
    return db.scalar(select(Load.id).where(Load.message_id == load.message_id, Load.id != load.id,
                                           Load.duplicate_of_id == other.id).limit(1)) is not None


def _weight_close(a, b) -> bool:
    if a in (None, "") or b in (None, ""):
        return True
    a, b = float(a), float(b)
    return abs(a - b) <= WEIGHT_TOLERANCE * max(a, b, 1.0)


def _last_clear(rules: dict):
    """When the end-of-day clear last ran (it is on), else None."""
    if not (rules.get("daily_clear") or {}).get("enabled"):
        return None
    v = rules.get("daily_clear_last_cutoff")
    if not v:
        return None
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def check_duplicate(db: Session, load: Load, rules: dict) -> DuplicateResult:
    cfg = rules.get("duplicate_detection", {})
    if not cfg.get("enabled", True):
        return DuplicateResult("none")
    flat = to_flat(load)
    fp = compute_fingerprint(flat)
    orgs = sharing_orgs(db, load.org_id)
    base = select(Load).where(Load.org_id.in_(orgs), Load.id != load.id, Load.status.in_(LIVE_STATUSES),
                              Load.created_at <= load.created_at)
    since = _last_clear(rules)
    if since is not None:
        # the end-of-day clear took everything off Truckstop: a load from an earlier day still sitting unposted in review
        # is stale, and must not hold today's fresh copy of the same list as "possible duplicate"
        base = base.where(Load.created_at >= since)
    today = business_today()
    if fp:
        for other in db.scalars(base.where(Load.fingerprint == fp).order_by(Load.created_at).limit(10)):
            if other.message_id is not None and other.message_id == load.message_id:
                continue  # rows of one list on the same lane (even identical ones, "x3") are separate trucks
            if _claimed_by_sibling(db, load, other):
                continue
            return _match(load, other, flat, to_flat(other),
                          f"Matches {_label(other, load.org_id)} (same reference, route, date, equipment).")
    ref = (flat.get("customer_load_reference") or "").strip()
    rk = route_key(flat)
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
                return _match(load, other, flat, of, f"Same booking/reference number {ref} and lane as "
                                                     f"{_label(other, load.org_id)}, which is still live.")
            # same booking on a daily list, but the earlier posting's pickup date has passed: a fresh re-list, post it
    if not ref and load.customer_profile_id is not None and _lane_known(flat):
        res = _standing_list_match(db, load, flat, base, today)
        if res is not None:
            if res.kind == "uncertain":
                candidates.append(res.other)
            else:
                return res
    if rk:
        sibling_ok = or_(Load.message_id.is_(None), Load.message_id != load.message_id)  # rows of one email = several trucks
        for other in db.scalars(base.where(Load.fingerprint.is_not(None), sibling_ok)
                                .order_by(Load.created_at.desc()).limit(500)):
            if other in candidates:
                continue
            of = to_flat(other)
            if route_key(of) != rk:
                continue
            if _claimed_by_sibling(db, load, other):
                continue  # another row of this email is that load; this row is one more truck on the lane
            oref = (of.get("customer_load_reference") or "").strip()
            if ref and oref and oref.lower() != ref.lower():
                continue  # different booking numbers: different loads on the same lane (e.g. bookings 400101 / 400102 / 400103)
            candidates.append(other)
            break
    if candidates:
        o = candidates[0]
        why = getattr(o, "_dup_why", None) or f"Possible duplicate or update of {_label(o, load.org_id)} (partial match); please confirm."
        return DuplicateResult("uncertain", o, why)
    return DuplicateResult("none")


def _standing_list_match(db: Session, load: Load, flat: dict, base, today) -> DuplicateResult | None:
    """Same customer, same lane, same trailer, no booking numbers, and the earlier load is still live."""
    mine_filled = _date_filled(db, load)
    eq = equipment_key(flat.get("equipment_type"))
    q = (base.where(Load.customer_profile_id == load.customer_profile_id,
                    or_(Load.message_id.is_(None), Load.message_id != load.message_id))
         .order_by((Load.status == S.POSTED_SUCCESSFULLY).desc(), Load.created_at).limit(200))
    maybe = None
    for other in db.scalars(q):
        of = to_flat(other)
        if (of.get("customer_load_reference") or "").strip() or not _same_lane(flat, of):
            continue
        oeq = equipment_key(of.get("equipment_type"))
        if eq and oeq and eq != oeq:
            continue
        od, d = of.get("pickup_date"), flat.get("pickup_date")
        if od and od < today.isoformat():
            continue  # the earlier load's day has passed: a fresh re-list
        if _claimed_by_sibling(db, load, other):
            continue
        same_day = od == d or mine_filled or _date_filled(db, other)
        if not same_day or not _weight_close(flat.get("weight"), of.get("weight")):
            if maybe is None:
                diff = (f"pickup date {od} vs {d}" if not same_day else f"weight {of.get('weight')} vs {flat.get('weight')}")
                other._dup_why = (f"Same customer and lane as {_label(other, load.org_id)}, which is still live, but the "
                                  f"{diff}: a second load or a change to it? Please confirm.")
                maybe = other
            continue
        return _match(load, other, flat, of, f"{_label(other, load.org_id)} is the same load from this customer's "
                                             f"earlier list (same lane and trailer) and is still live.")
    return DuplicateResult("uncertain", maybe) if maybe is not None else None


def _lane_known(flat: dict) -> bool:
    return all(flat.get(k) for k in ("pickup_city", "pickup_state", "delivery_city", "delivery_state"))


def _same_lane(a: dict, b: dict) -> bool:
    keys = ("pickup_city", "pickup_state", "delivery_city", "delivery_state")
    return all(str(a.get(k) or "").strip().lower() == str(b.get(k) or "").strip().lower() for k in keys)
