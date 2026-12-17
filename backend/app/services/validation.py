"""Validation engine: required fields, formats, business rules, confidence, conflicts, Truckstop mapping/schema.
A load is valid only when there are NO error-severity issues."""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from ..fields import FIELD_BY_KEY, HARD_REQUIRED
from ..timeutil import business_today
from .load_repo import to_flat, field_meta
from .truckstop.mapping import build_payload, validate_payload
from .truckstop.numbers import load_number

MAX_WEIGHT_LBS = 200_000
MAX_DIM_FT = 200


@dataclass
class ValidationOutcome:
    issues: list[dict] = field(default_factory=list)
    payload: dict | None = None

    @property
    def is_valid(self) -> bool:
        return not any(i["severity"] == "error" for i in self.issues)

    @property
    def errors(self):
        return [i for i in self.issues if i["severity"] == "error"]


# Fields that never change what carriers are offered: a disagreement in them is shown, it does not hold the load.
INFO_ONLY_FIELDS = {"rate_type", "rate_notes", "special_instructions", "load_notes", "equipment_requirements",
                    "pallet_count", "piece_count", "pickup_contact_name", "pickup_contact_phone", "pickup_reference",
                    "delivery_contact_name", "delivery_contact_phone", "delivery_reference", "pickup_company",
                    "delivery_company"}


def _issue(code, kind, field_key, msg, severity="error"):
    return {"code": code, "kind": kind, "severity": severity, "field": field_key, "message": msg}


def label(key: str) -> str:
    return FIELD_BY_KEY[key].label if key in FIELD_BY_KEY else key


def policy_matches(load, flat: dict, rules: dict, mapping_cfg: dict | None) -> list[dict] | None:
    """Deterministic Posting Policy rules matching this load, in order (None when the policy is off)."""
    from ..policy import engine
    from ..policy.settings import from_rules
    from .truckstop.mapping import merged_mapping
    policy = from_rules(rules)
    if not policy.get("enabled"):
        return None
    return engine.matched_rules(policy.get("rules") or [], engine.load_context(load, flat), merged_mapping(mapping_cfg))


def public_payload(load, flat: dict, payload: dict, matched: list[dict] | None) -> tuple[dict, list[str]]:
    """The carrier-facing version of a payload under the organization's Posting Policy."""
    from ..policy.customers import private_terms
    from ..policy.public import to_public
    if matched is None:
        return payload, []
    profile = load.customer_profile
    sender = load.message.sender if load.message is not None else None
    return to_public(payload, flat, matched, terms=private_terms(profile, sender, flat),
                     carrier_notes=profile.carrier_notes if profile is not None else None,
                     margin_pct=profile.margin_pct if profile is not None else None,
                     without_rate=bool(profile.post_without_rate) if profile is not None else False,
                     customer=profile.name if profile is not None else "customer")


def validate_load(db, load, rules: dict, mapping_cfg: dict | None, *, post_as_user_id: str | None = None,
                  today: date | None = None) -> ValidationOutcome:
    out = ValidationOutcome()
    flat = to_flat(load)
    meta = field_meta(db, load)
    today = today or business_today()  # pickup-in-the-past is judged by the business-local date, not UTC
    required = sorted(set(rules.get("required_fields", [])) | set(HARD_REQUIRED))
    min_conf = float(rules.get("min_confidence", 0.7))
    iss = out.issues

    # E. conflicts (any field)
    for k, m in meta.items():
        if m.get("conflict"):
            vals = ", ".join(f"{c['value']} ({c.get('source')})" for c in m.get("candidates", []))
            iss.append(_issue("conflict", "conflict", k, f"{label(k)} has conflicting values: {vals}. Pick the correct one.",
                              "warning" if k in INFO_ONLY_FIELDS and k not in rules.get("required_fields", []) else "error"))

    # A. mandatory + B. invalid-vs-missing
    for k in required:
        if flat.get(k) in (None, ""):
            m = meta.get(k)
            if m and m.get("conflict"):
                continue
            if m and m.get("candidates"):
                raw = m["candidates"][0].get("value")
                iss.append(_issue("invalid_value", "invalid", k, f"{label(k)}: could not interpret '{raw}'."))
            else:
                iss.append(_issue("missing_required", "missing", k, f"{label(k)} is required for Truckstop posting and was not found."))
    for k, m in meta.items():
        if k not in required and flat.get(k) in (None, "") and m.get("candidates") and not m.get("conflict"):
            iss.append(_issue("invalid_value", "invalid", k, f"{label(k)}: could not interpret '{m['candidates'][0].get('value')}'.",
                              "warning"))

    # B. formats / ranges
    for pre in ("pickup", "delivery"):
        d = flat.get(f"{pre}_date")
        if d:
            try:
                dd = date.fromisoformat(d)
                if pre == "pickup" and dd < today:
                    iss.append(_issue("date_in_past", "business", f"{pre}_date", f"Pickup date {d} is in the past."))
                if (dd - today).days > 366:
                    iss.append(_issue("date_far_future", "business", f"{pre}_date", f"{label(pre + '_date')} {d} is over a year away."))
            except ValueError:
                iss.append(_issue("invalid_date", "invalid", f"{pre}_date", f"{label(pre + '_date')} '{d}' is not a valid date."))
        st, co = flat.get(f"{pre}_state"), flat.get(f"{pre}_country")
        if st and co:
            from .normalization import state_country
            sc = state_country(st)
            if sc and sc != co:
                iss.append(_issue("state_country_mismatch", "invalid", f"{pre}_country",
                                  f"{label(pre + '_state')} {st} does not belong to country {co}."))
        z = flat.get(f"{pre}_zip")
        if z and co == "US" and not re.fullmatch(r"\d{5}(-\d{4})?", z):
            iss.append(_issue("invalid_zip", "invalid", f"{pre}_zip", f"{label(pre + '_zip')} '{z}' is not a valid US ZIP."))
        e, l = flat.get(f"{pre}_early_time"), flat.get(f"{pre}_late_time")
        from .normalization import is_overnight
        if e and l and e > l and not is_overnight(e, l):  # 22:00-05:00 is a real overnight window, not a typo
            iss.append(_issue("window_inverted", "business", f"{pre}_early_time", f"{label(pre + '_early_time')} {e} is after late time {l}."))
    w = flat.get("weight")
    if w is not None and not (0 < w <= MAX_WEIGHT_LBS):
        iss.append(_issue("invalid_weight", "invalid", "weight", f"Weight {w} lbs is outside the valid range (0-{MAX_WEIGHT_LBS})."))
    for k in ("length", "width", "height"):
        v = flat.get(k)
        if v is not None and not (0 < v <= MAX_DIM_FT):
            iss.append(_issue("invalid_dimension", "invalid", k, f"{label(k)} {v} is outside the valid range."))
    for k in ("rate", "all_in_rate"):
        v = flat.get(k)
        if v is not None:
            mx = rules.get("max_rate")
            if v <= 0 or (mx and v > float(mx)):
                iss.append(_issue("invalid_rate", "business", k, f"{label(k)} {v} fails the configured rate rules."))
    if flat.get("currency") is None and (flat.get("rate") is not None or flat.get("all_in_rate") is not None):
        pass  # default currency applied by the mapping layer (configurable), not guessed here

    # C. business: sequencing / locations
    pd, dd_ = flat.get("pickup_date"), flat.get("delivery_date")
    if pd and dd_ and dd_ < pd:
        iss.append(_issue("delivery_before_pickup", "business", "delivery_date",
                          f"Delivery date {dd_} is before pickup date {pd}."))
    if (flat.get("pickup_city") and flat.get("pickup_city") == flat.get("delivery_city")
            and flat.get("pickup_state") == flat.get("delivery_state")
            and (flat.get("pickup_address") or "") == (flat.get("delivery_address") or "")):
        iss.append(_issue("same_location", "business", "delivery_city", "Pickup and delivery are the same location."))

    # D. confidence on values that will be sent
    for k, m in meta.items():
        c = m.get("confidence")
        if flat.get(k) in (None, "") or c is None or m.get("conflict"):
            continue
        if c < min_conf:
            sev = "error" if k in required else "warning"
            iss.append(_issue("low_confidence", "low_confidence", k,
                              f"{label(k)} '{flat[k]}' has low confidence ({c:.2f} < {min_conf:.2f}); please confirm.", sev))

    # F. Truckstop mapping (only when basics are present, otherwise it just repeats 'missing')
    # Equipment/commodity mapping problems are always reported; schema validation only once basics are present.
    payload, map_issues = build_payload(flat, internal_load_id=load_number(db, load.org_id, load.internal_load_id, mapping_cfg or {}),
                                        mapping_cfg=mapping_cfg,
                                        post_as_user_id=post_as_user_id)
    missing = {i["field"] for i in iss if i["code"] in ("missing_required", "conflict", "invalid_value")}
    iss.extend(i for i in map_issues if i.get("field") not in missing)  # "Equipment 'None' is not mapped" repeats 'missing'
    matched = policy_matches(load, flat, rules, mapping_cfg)  # Posting Policy (None when switched off)
    if matched:
        from ..policy.engine import controls
        iss.extend(controls(matched, {"block"}))  # 'block' holds the load even after a person approves it
    if payload is not None:  # Posting Policy step 2: what carriers see
        payload, _changes = public_payload(load, flat, payload, matched)
    if payload is not None and not out.errors:
        schema_issues = validate_payload(payload)
        iss.extend(schema_issues)
        if not schema_issues:
            out.payload = payload
    return out
