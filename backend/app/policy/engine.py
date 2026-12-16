"""The rule engine: decides which rules match a load and what their actions do. Pure functions, no database writes.

Rules run top to bottom. Every enabled rule whose customer scope and conditions match applies; a matching rule with
"stop" ends the list for that load. Rules with an AI condition are not decided here (see policy/ai.py); they can only
send to review or warn.

Where the actions take effect:
  fill                       -> right after AI extraction (policy/enrich.py), only for fields the email left empty
  rate, rate_round, public,
  note, block                -> every time the Truckstop posting is built (policy/public.py, validation)
  review, warning            -> before automatic posting (orchestrator), not after a person has approved the load
The carrier rate is always recomputed from the stored customer rate, so no adjustment is ever applied twice."""
import math
from datetime import datetime, timedelta
from ..timeutil import business_tz
from .schema import NO_VALUE_OPS, PUBLIC_ITEMS

DAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


# ------------------------------------------------------------------ context
def context(flat: dict, *, sender: str | None = None, subject: str | None = None, body: str | None = None,
            received_at: datetime | None = None, customer_id=None) -> dict:
    ctx = dict(flat)
    ctx["email_text"] = f"{subject or ''}\n{body or ''}"
    ctx["sender"] = sender or ""
    ctx["customer_id"] = str(customer_id) if customer_id else None
    if received_at is not None:
        local = received_at.astimezone(business_tz())
        ctx["email_received_time"] = local.strftime("%H:%M")
        ctx["email_received_day"] = DAY_NAMES[local.weekday()]
        ctx["_received_local"] = local
    else:
        ctx["email_received_time"] = ctx["email_received_day"] = None
        ctx["_received_local"] = None
    return ctx


def load_context(load, flat: dict) -> dict:
    msg = load.message
    return context(flat, sender=msg.sender if msg else None, subject=msg.subject if msg else None,
                   body=msg.body_text if msg else None, received_at=msg.received_at if msg else None,
                   customer_id=load.customer_profile_id)


# ------------------------------------------------------------------ conditions
def _num(v):
    try:
        return float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip().lower() for x in v if str(x).strip()]
    return [x.strip().lower() for x in str(v or "").split(",") if x.strip()]


def _same(field: str, actual, wanted, mapping: dict | None) -> bool:
    a, w = str(actual).strip().lower(), str(wanted).strip().lower()
    if field == "email_received_day":
        day = a
        return w == day or (w == "weekday" and DAY_NAMES.index(day) < 5) or (w == "weekend" and DAY_NAMES.index(day) >= 5)
    if field == "equipment_type" and mapping is not None:
        from ..services.truckstop.mapping import map_equipment
        ia, iw = map_equipment(str(actual), mapping), map_equipment(str(wanted), mapping)
        if ia is not None and iw is not None:
            return ia == iw
    an, wn = _num(actual), _num(wanted)
    if an is not None and wn is not None and field not in ("pickup_zip", "delivery_zip"):
        return an == wn
    return a == w


def condition_matches(c: dict, ctx: dict, mapping: dict | None = None) -> bool:
    field, op, want = c["field"], c["op"], c.get("value")
    v = ctx.get(field)
    empty = v in (None, "", [])
    if op == "is_empty":
        return empty
    if op == "is_not_empty":
        return not empty
    if empty:
        return op in ("not_equals", "not_in", "not_contains")
    if op == "equals":
        return _same(field, v, want, mapping)
    if op == "not_equals":
        return not _same(field, v, want, mapping)
    if op in ("in", "not_in"):
        hit = any(_same(field, v, w, mapping) for w in _list(want))
        return hit if op == "in" else not hit
    if op in ("contains", "not_contains"):
        hit = str(want).strip().lower() in str(v).lower()
        return hit if op == "contains" else not hit
    if field == "email_received_time":  # "HH:MM" strings compare correctly as text
        a, b = str(v), str(want)
    else:
        a, b = _num(v), _num(want)
        if a is None or b is None:
            return False
    return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]


def in_scope(rule: dict, ctx: dict) -> bool:
    ids = rule.get("customer_ids") or []
    return not ids or ctx.get("customer_id") in ids


def matched_rules(rules: list[dict], ctx: dict, mapping: dict | None = None) -> list[dict]:
    """Deterministic rules that apply to this load, in order, honouring 'stop'. AI-condition rules are skipped."""
    out = []
    for r in rules or []:
        if not r.get("enabled", True) or r.get("ai_condition") or not in_scope(r, ctx):
            continue
        if all(condition_matches(c, ctx, mapping) for c in r.get("conditions") or []):
            out.append(r)
            if r.get("stop"):
                break
    return out


def ai_candidates(rules: list[dict], ctx: dict, mapping: dict | None = None) -> list[dict]:
    """AI-condition rules whose customer scope and ordinary conditions match (the AI then judges the rest)."""
    out = []
    for r in rules or []:
        if r.get("enabled", True) and r.get("ai_condition") and in_scope(r, ctx) \
                and all(condition_matches(c, ctx, mapping) for c in r.get("conditions") or []):
            out.append(r)
    return out


# ------------------------------------------------------------------ actions
def _round(v: float, mode: str, to: float) -> float:
    q = v / to
    q = math.floor(q + 1e-9) if mode == "down" else math.ceil(q - 1e-9) if mode == "up" else math.floor(q + 0.5)
    return round(q * to, 2)


def carrier_rate(customer_rate: float | None, matched: list[dict], margin_pct: float | None = None,
                 customer: str = "customer") -> tuple[float | None, list[str]]:
    """margin_pct (set on the customer's profile) replaces the rate rules' own changes; their rounding still applies."""
    if customer_rate is None:
        return None, []
    r, steps, rounded = float(customer_rate), [], False
    if margin_pct is not None:
        r = r * (1 - float(margin_pct) / 100)
        steps.append(f"{customer} margin {float(margin_pct):g}%: minus {float(margin_pct):g}% → ${r:,.2f}")
    for rule in matched:
        for a in rule.get("actions") or []:
            if a["type"] == "rate" and margin_pct is not None:
                continue
            if a["type"] == "rate":
                v, op = float(a["value"]), a["op"]
                r = {"minus_pct": r * (1 - v / 100), "plus_pct": r * (1 + v / 100), "minus_amount": r - v,
                     "plus_amount": r + v, "set": v, "min": max(r, v), "max": min(r, v)}[op]
                rounded = False
                what = {"minus_pct": f"minus {v:g}%", "plus_pct": f"plus {v:g}%", "minus_amount": f"minus ${v:,.2f}",
                        "plus_amount": f"plus ${v:,.2f}", "set": f"set to ${v:,.2f}", "min": f"at least ${v:,.2f}",
                        "max": f"at most ${v:,.2f}"}[op]
            elif a["type"] == "rate_round":
                r = _round(r, a["mode"], float(a["to"]))
                rounded = True
                what = f"rounded {a['mode'] if a['mode'] in ('up', 'down') else ''} to ${float(a['to']):g}".replace("  ", " ")
            else:
                continue
            steps.append(f"{rule['name']}: {what} → ${r:,.2f}")
    if not rounded:
        r = round(r, 2)
    return max(r, 0.0), steps


def public_state(matched: list[dict]) -> tuple[dict, list[str]]:
    """(item -> include?, carrier notes). Baseline: everything private is withheld."""
    state = {k: False for k in PUBLIC_ITEMS}
    notes = []
    for rule in matched:
        for a in rule.get("actions") or []:
            if a["type"] == "public":
                state[a["item"]] = bool(a["show"])
            elif a["type"] == "note" and (a.get("text") or "").strip():
                notes.append(a["text"].strip())
    return state, notes


def controls(matched: list[dict], types: set[str]) -> list[dict]:
    sev = {"block": "error", "review": "error", "warning": "warning"}
    return [{"code": f"policy_{a['type']}", "kind": "policy", "severity": sev[a["type"]], "field": None,
             "message": f"{a.get('text') or a['type']} (rule: {rule['name']})"[:500], "rule_id": rule["id"]}
            for rule in matched for a in rule.get("actions") or [] if a["type"] in types]


def date_value(token: str, ctx: dict) -> str | None:
    local = ctx.get("_received_local")
    if token == "next_available":  # same day before 12 PM (business time), else the next business day
        from .customers import DEFAULT_CUTOFF, next_available
        return next_available(local, DEFAULT_CUTOFF)[0] if local else None
    if token == "same_day":
        return local.date().isoformat() if local else None
    if token == "next_business_day":
        if not local:
            return None
        d = local.date() + timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        return d.isoformat()
    return token


def fills(matched: list[dict], ctx: dict) -> list[tuple[str, object, dict]]:
    """(field, value, rule) for every fill action whose field is empty; the first rule to fill a field wins."""
    from ..fields import FIELD_BY_KEY
    out, done = [], set()
    for rule in matched:
        for a in rule.get("actions") or []:
            if a["type"] != "fill" or a["field"] in done or ctx.get(a["field"]) not in (None, ""):
                continue
            v = a["value"]
            if a["field"] in ("pickup_date", "delivery_date"):
                v = date_value(str(v), ctx)
            elif FIELD_BY_KEY[a["field"]].type == "number":
                v = _num(v)
            if v in (None, ""):
                continue
            out.append((a["field"], v, rule))
            done.add(a["field"])
    return out
