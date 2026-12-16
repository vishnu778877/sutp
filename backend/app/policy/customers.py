"""Customer master data: recognising which customer an email is from.

Order (first hit wins):
  1. the sender address is listed on a profile            ("sender email")
  2. the sender's domain (or a parent domain) is listed    ("sender domain")
  2b. a forwarded email: the original sender in the body's 'From:' header line, by address then by domain
  3. exactly one profile's name or alias appears in the subject or body as a whole word ("name in email") - this is how a
     load forwarded by our own staff is still recognised. Two or more profiles named in one email -> no match (we never
     guess between customers)."""
import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..models import CustomerProfile

EDITABLE = ("name", "is_active", "sender_emails", "email_domains", "aliases", "default_equipment_type",
            "default_equipment_requirements", "default_commodity", "default_weight_lbs", "same_day_pickup",
            "pickup_cutoff", "operational_instructions", "carrier_notes", "margin_pct", "post_without_rate")
DEFAULT_CUTOFF = "12:00"


def pickup_date_for(received_local: datetime | None, cutoff: str | None) -> tuple[str | None, str]:
    """Same-day pickup: an email received on a business day before the cutoff -> that day; otherwise (at or after the
    cutoff, or on a weekend) -> the next business day. Times are in the business time zone. Returns (date, why)."""
    if received_local is None:
        return None, ""
    cutoff = cutoff or DEFAULT_CUTOFF
    when = received_local.strftime("%a %m/%d %I:%M %p").replace(" 0", " ")
    if received_local.weekday() < 5 and received_local.strftime("%H:%M") < cutoff:
        return received_local.date().isoformat(), f"email received {when}, before the {cutoff} cutoff: same-day pickup"
    d = received_local.date() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    why = "after the" if received_local.weekday() < 5 else "on a weekend; cutoff"
    return d.isoformat(), f"email received {when}, {why} {cutoff} cutoff: next business day"


def next_available(received_at: datetime | None, cutoff: str | None, now: datetime | None = None) -> tuple[str | None, str]:
    """pickup_date_for() from an email's arrival time (any time zone; naive = UTC). When the email is processed late
    (e.g. after processing was paused) and that day has already passed, the date is worked out from now instead: a
    load is never posted for a day that is over."""
    from ..timeutil import business_tz
    if received_at is None:
        return None, ""
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=timezone.utc)
    day, why = pickup_date_for(received_at.astimezone(business_tz()), cutoff)
    now_local = (now or datetime.now(timezone.utc)).astimezone(business_tz())
    if day and day < now_local.date().isoformat():
        day, why = pickup_date_for(now_local, cutoff)
        why = why.replace("email received", "processed")
    return day, why


def _clean_list(values, *, lower=True) -> list[str]:
    out = []
    for v in values or []:
        s = str(v).strip()
        if lower:
            s = s.lower()
        if s and s not in out:
            out.append(s)
    return out


def normalize(data: dict) -> dict:
    """Tidy user input: trimmed text, lower-case addresses/domains without '@', blank -> None."""
    out = {}
    for k in EDITABLE:
        if k not in data:
            continue
        v = data[k]
        if k == "sender_emails":
            v = _clean_list(v)
        elif k == "email_domains":
            v = [d.lstrip("@") for d in _clean_list(v)]
        elif k == "aliases":
            v = _clean_list(v, lower=False)
        elif k == "pickup_cutoff":
            v = (v or "").strip() or None
            if v is not None:
                m = re.fullmatch(r"(\d{1,2}):(\d{2})", v)
                if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                    raise ValueError("Pickup cutoff must be a time like 12:00 (24-hour).")
                v = f"{int(m.group(1)):02d}:{m.group(2)}"
        elif k == "margin_pct":
            if v is not None and not (0 <= float(v) < 100):
                raise ValueError("Margin % must be between 0 and 99.")
            v = None if v is None else round(float(v), 2)
        elif k == "post_without_rate":
            v = bool(v)
        elif k == "default_weight_lbs":
            if v is not None and not (0 < v <= 200000):
                raise ValueError("Default weight must be between 1 and 200,000 lbs.")
        elif isinstance(v, str):
            v = v.strip() or None
        out[k] = v
    return out


def sender_address(sender: str | None) -> str:
    return (parseaddr(sender or "")[1] or "").strip().lower()


_FWD_FROM = re.compile(r"^[\s>*]*From:\**\s*(.+)$", re.I | re.M)
_ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def forwarded_senders(body: str | None) -> list[str]:
    """Sender addresses of forwarded/quoted messages ('From: Jane <jane@shipper.com>' header lines), newest first.
    Only 'From:' header lines count: addresses written elsewhere in a load list (a receiver's email) are ignored."""
    out = []
    for m in _FWD_FROM.finditer(body or ""):
        a = _ADDR.search(m.group(1))
        if a and a.group(0).lower() not in out:
            out.append(a.group(0).lower())
    return out


def _names(p: CustomerProfile) -> list[str]:
    return [n for n in [p.name, *(p.aliases or [])] if n and len(n.strip()) >= 3]


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(name.strip().lower())}(?![a-z0-9])", text) is not None


def match_customer(db: Session, org_id, *, sender: str | None, subject: str | None = "", body: str | None = ""
                   ) -> tuple[CustomerProfile | None, str]:
    """Returns (profile, how it was recognised) or (None, "")."""
    profiles = list(db.scalars(select(CustomerProfile).where(CustomerProfile.org_id == org_id,
                                                             CustomerProfile.is_active.is_(True))))
    if not profiles:
        return None, ""
    addr = sender_address(sender)
    if addr:
        for p in profiles:
            if addr in (p.sender_emails or []):
                return p, f"sender email {addr}"
        domain = addr.rsplit("@", 1)[-1]
        for p in profiles:
            for d in p.email_domains or []:
                if domain == d or domain.endswith("." + d):
                    return p, f"sender domain {d}"
    for fwd in forwarded_senders(body):  # a load forwarded by our own staff: the original sender is in the body
        for p in profiles:
            if fwd in (p.sender_emails or []):
                return p, f"forwarded from {fwd}"
        domain = fwd.rsplit("@", 1)[-1]
        for p in profiles:
            for d in p.email_domains or []:
                if domain == d or domain.endswith("." + d):
                    return p, f"forwarded from domain {d}"
    text = f"{subject or ''}\n{body or ''}".lower()
    hits =[(p, n) for p in profiles for n in _names(p) if _mentions(text, n)]
    found = {p.id: (p, n) for p, n in hits}
    if len(found) == 1:
        p, n = next(iter(found.values()))
        return p, f"name \"{n}\" in the email"
    return None, ""


def private_terms(profile: CustomerProfile | None, sender: str | None, flat: dict) -> list[str]:
    """Words that identify the customer and must not appear in a public posting."""
    terms = []
    if profile is not None:
        terms += _names(profile)
    display, addr = parseaddr(sender or "")
    if display and len(display.strip()) >= 3:
        terms.append(display.strip())
    if addr and "@" in addr:
        label = addr.rsplit("@", 1)[-1].split(".")[0]
        if len(label) >= 4 and label.lower() not in ("gmail", "yahoo", "hotmail", "outlook", "icloud", "live", "aol"):
            terms.append(label)
    for k in ("pickup_company", "delivery_company", "pickup_contact_name", "delivery_contact_name"):
        if flat.get(k) and len(str(flat[k]).strip()) >= 3:
            terms.append(str(flat[k]).strip())
    seen, out = set(), []
    for t in sorted(terms, key=len, reverse=True):  # longest first so "Northwind Steel" goes before "Northwind"
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def as_dict(p: CustomerProfile) -> dict:
    return {"id": str(p.id), **{k: getattr(p, k) for k in EDITABLE},
            "updated_by": p.updated_by, "updated_at": p.updated_at.isoformat() if p.updated_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None}
