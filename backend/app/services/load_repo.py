"""Bridge between the flat field catalogue and the normalized relational load tables."""
import hashlib
import uuid
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from ..fields import FIELD_KEYS, LoadStatus as S
from ..models import (ConnectedEmailAccount, GmailMessage, Load, LoadStop, LoadContact, LoadRate, LoadDimension, LoadFieldSource,
                      Organization, OrganizationMember)

_LOAD_COLS = ["customer_load_reference", "commodity", "equipment_type", "equipment_requirements", "truck_quantity",
              "special_instructions", "load_notes"]
_STOP_COLS = {"company": "company", "address": "address", "city": "city", "state": "state", "zip": "zip",
              "country": "country", "date": "stop_date", "early_time": "early_time", "late_time": "late_time",
              "reference": "reference"}


def next_internal_id(db: Session, org_id) -> str:
    # row-level lock serializes id allocation across workers
    org = db.scalar(select(Organization).where(Organization.id == org_id).with_for_update())
    org.load_seq += 1
    return f"LD-{org.load_seq:06d}"


def mailbox_owner(db: Session, message_id) -> uuid.UUID | None:
    """The person whose mailbox the email arrived in."""
    if message_id is None:
        return None
    return db.scalar(select(ConnectedEmailAccount.user_id).join(GmailMessage, GmailMessage.account_id == ConnectedEmailAccount.id)
                     .where(GmailMessage.id == message_id))


def next_owner_seq(db: Session, org_id, user_id) -> int | None:
    """The next number in this person's series (row lock, like the organization's counter)."""
    m = db.scalar(select(OrganizationMember).where(OrganizationMember.org_id == org_id, OrganizationMember.user_id == user_id)
                  .with_for_update())
    if m is None or m.load_series is None:
        return None
    m.load_seq += 1
    return m.load_seq


def new_load(db: Session, org_id, message_id, load_index: int) -> Load:
    owner = mailbox_owner(db, message_id)
    load = Load(org_id=org_id, internal_load_id=next_internal_id(db, org_id), message_id=message_id,
                load_index=load_index, status=S.EMAIL_RECEIVED, owner_user_id=owner,
                owner_seq=next_owner_seq(db, org_id, owner) if owner else None)
    load.stops = [LoadStop(org_id=org_id, sequence=1, stop_type="pickup"),
                  LoadStop(org_id=org_id, sequence=2, stop_type="delivery")]
    for s in load.stops:
        s.contacts = [LoadContact(org_id=org_id)]
    load.rate = LoadRate(org_id=org_id)
    load.dimensions = LoadDimension(org_id=org_id)
    db.add(load)
    db.flush()
    return load


def _stop(load: Load, kind: str) -> LoadStop:
    for s in load.stops:
        if s.stop_type == kind:
            return s
    raise KeyError(kind)


def to_flat(load: Load) -> dict:
    f: dict = {k: None for k in FIELD_KEYS}
    for c in _LOAD_COLS:
        f[c] = getattr(load, c)
    d, r = load.dimensions, load.rate
    if d:
        f.update(weight=_n(d.weight_lbs), length=_n(d.length), width=_n(d.width), height=_n(d.height),
                 pallet_count=d.pallet_count, piece_count=d.piece_count)
    if r:
        f.update(rate=_n(r.offered_rate), all_in_rate=_n(r.all_in_rate), currency=r.currency, rate_type=r.rate_type,
                 rate_notes=r.notes)
    for kind in ("pickup", "delivery"):
        s = _stop(load, kind)
        for k, col in _STOP_COLS.items():
            f[f"{kind}_{k}"] = getattr(s, col)
        c = s.contacts[0] if s.contacts else None
        f[f"{kind}_contact_name"] = c.name if c else None
        f[f"{kind}_contact_phone"] = c.phone if c else None
    return f


def _n(v):
    return None if v is None else float(v)


def apply_flat(db: Session, load: Load, flat: dict) -> None:
    """Write (a subset of) flat values into the normalized tables. None clears the field."""
    for c in _LOAD_COLS:
        if c in flat:
            setattr(load, c, flat[c])
    d = load.dimensions
    for k, col in (("weight", "weight_lbs"), ("length", "length"), ("width", "width"), ("height", "height"),
                   ("pallet_count", "pallet_count"), ("piece_count", "piece_count")):
        if k in flat:
            setattr(d, col, flat[k])
    r = load.rate
    for k, col in (("rate", "offered_rate"), ("all_in_rate", "all_in_rate"), ("currency", "currency"),
                   ("rate_type", "rate_type"), ("rate_notes", "notes")):
        if k in flat:
            setattr(r, col, flat[k])
    for kind in ("pickup", "delivery"):
        s = _stop(load, kind)
        for k, col in _STOP_COLS.items():
            if f"{kind}_{k}" in flat:
                setattr(s, col, flat[f"{kind}_{k}"])
        if s.contacts:
            c = s.contacts[0]
        else:
            c = LoadContact(org_id=load.org_id)
            s.contacts.append(c)
        if f"{kind}_contact_name" in flat:
            c.name = flat[f"{kind}_contact_name"]
        if f"{kind}_contact_phone" in flat:
            c.phone = flat[f"{kind}_contact_phone"]
    db.flush()


def set_field_source(db: Session, load: Load, key: str, *, value, source, confidence, evidence, conflict=False,
                     candidates=None) -> None:
    row = db.scalar(select(LoadFieldSource).where(LoadFieldSource.load_id == load.id, LoadFieldSource.field_key == key))
    if row is None:
        row = LoadFieldSource(org_id=load.org_id, load_id=load.id, field_key=key)
        db.add(row)
    row.value = None if value is None else str(value)
    row.source = source
    row.confidence = confidence
    row.evidence = evidence
    row.is_conflict = conflict
    row.candidates = candidates or []


def field_meta(db: Session, load: Load) -> dict:
    out = {}
    for r in db.scalars(select(LoadFieldSource).where(LoadFieldSource.load_id == load.id)):
        out[r.field_key] = {"confidence": float(r.confidence) if r.confidence is not None else None,
                            "source": r.source, "evidence": r.evidence, "conflict": r.is_conflict,
                            "candidates": r.candidates or []}
    return out


def compute_fingerprint(flat: dict) -> str | None:
    """Stable identity of a load: ref + route + date + equipment. None when the route/date is unknown."""
    parts = [flat.get("pickup_city"), flat.get("pickup_state"), flat.get("delivery_city"), flat.get("delivery_state"),
             flat.get("pickup_date")]
    if not all(parts):
        return None
    norm = "|".join(str(p).strip().lower() for p in parts)
    norm += "|" + equipment_key(flat.get("equipment_type"))
    norm += "|" + str(flat.get("customer_load_reference") or "").strip().lower()
    return hashlib.sha256(norm.encode()).hexdigest()


def equipment_key(text) -> str:
    """The trailer as Truckstop understands it, so 'FLAT BED', 'Flatbed' and 'FLAT BED TRUCKS' (the AI words the same
    list differently each hour) are one load, not three."""
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    from .truckstop.mapping import map_equipment, merged_mapping
    try:
        eid = map_equipment(raw, merged_mapping(None))
    except Exception:
        eid = None
    return f"#{eid}" if eid else raw


def route_key(flat: dict) -> tuple | None:
    parts = (flat.get("pickup_city"), flat.get("pickup_state"), flat.get("delivery_city"), flat.get("delivery_state"),
             flat.get("pickup_date"))
    if not all(parts):
        return None
    return tuple(str(p).strip().lower() for p in parts)


def load_by_id(db: Session, org_id, load_id, *, for_update: bool = False) -> Load | None:
    q = select(Load).where(Load.id == load_id, Load.org_id == org_id)
    if for_update:
        q = q.with_for_update()
    return db.scalar(q)
