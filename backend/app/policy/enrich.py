"""Policy step 1, right after AI extraction: recognise the customer, then fill ONLY what the email left empty.

Order: the email's own values always win; then the customer profile's defaults (equipment, requirements, commodity);
then 'fill' actions of matching rules, top to bottom. A field the AI saw but could not read is never filled: it goes to
review. When the email and the profile disagree on equipment, the email's value is kept and a warning is shown.
Every value filled here is recorded as the field's source and in the activity log."""
from datetime import timezone
from sqlalchemy.orm import Session
from ..models import GmailMessage, Load
from ..services.activity import log_activity
from ..services.load_repo import apply_flat, field_meta, set_field_source, to_flat
from ..services.truckstop import service as ts_service
from ..services.truckstop.mapping import map_equipment, merged_mapping
from . import engine
from ..timeutil import business_tz
from .customers import match_customer, pickup_date_for

SOURCE_PROFILE = "customer_profile"
SOURCE_RULE = "policy_rule"
PROFILE_FIELDS = (("equipment_type", "default_equipment_type"),
                  ("equipment_requirements", "default_equipment_requirements"),
                  ("commodity", "default_commodity"),
                  ("weight", "default_weight_lbs"))
INT_FIELDS = {"truck_quantity", "pallet_count", "piece_count"}


def enrich_new_load(db: Session, load: Load, msg: GmailMessage, policy: dict) -> list[dict]:
    """Returns extra validation issues (warnings) to carry forward. Changes the load in place."""
    if not policy.get("enabled"):
        return []
    issues, applied = [], []
    integ = ts_service.get_integration(db, load.org_id)
    mapping = merged_mapping(integ.mapping_config if integ else None)
    profile, how = match_customer(db, load.org_id, sender=msg.sender, subject=msg.subject, body=msg.body_text)
    flat, meta = to_flat(load), field_meta(db, load)
    unreadable = {k for k, m in meta.items() if m.get("candidates")}  # the AI saw something here: a person decides

    if profile is not None:
        load.customer_profile_id = profile.id
        applied.append(f"customer {profile.name} (recognised by {how})")
        for field, attr in PROFILE_FIELDS:
            default = getattr(profile, attr)
            if not default:
                continue
            if flat.get(field) in (None, "") and field not in unreadable:
                apply_flat(db, load, {field: default})
                set_field_source(db, load, field, value=default, source=SOURCE_PROFILE, confidence=1.0,
                                 evidence=f"Customer profile '{profile.name}' (the email did not say)")
                flat[field] = default
                applied.append(f"{field.replace('_', ' ')} = {default} (customer profile)")
            elif field == "equipment_type" and flat.get(field):
                a, b = map_equipment(flat[field], mapping), map_equipment(default, mapping)
                if a is not None and b is not None and a != b:
                    issues.append({"code": "profile_mismatch", "kind": "policy", "severity": "warning", "field": field,
                                   "message": f"The email asks for '{flat[field]}' but {profile.name}'s profile says "
                                              f"'{default}'. The email's value is used; check it is right."})
        if profile.same_day_pickup and flat.get("pickup_date") in (None, "") and "pickup_date" not in unreadable:
            at = msg.received_at
            if at is not None and at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            local = at.astimezone(business_tz()) if at else None
            day, why = pickup_date_for(local, profile.pickup_cutoff)
            if day:
                apply_flat(db, load, {"pickup_date": day})
                set_field_source(db, load, "pickup_date", value=day, source=SOURCE_PROFILE, confidence=1.0,
                                 evidence=f"Customer profile '{profile.name}': {why} (the email gave no date)"[:500])
                flat["pickup_date"] = day
                applied.append(f"pickup date = {day} (customer profile: {why})")

    ctx = engine.context(flat, sender=msg.sender, subject=msg.subject, body=msg.body_text, received_at=msg.received_at,
                         customer_id=load.customer_profile_id)
    matched = engine.matched_rules(policy.get("rules") or [], ctx, mapping)
    for field, value, rule in engine.fills(matched, ctx):
        if field in unreadable:
            continue
        if field in INT_FIELDS:
            value = int(value)
        apply_flat(db, load, {field: value})
        set_field_source(db, load, field, value=value, source=SOURCE_RULE, confidence=1.0,
                         evidence=f"Rule '{rule['name']}' (the email did not say)"[:500])
        applied.append(f"{field.replace('_', ' ')} = {value} (rule '{rule['name']}')")
    if applied:
        log_activity(db, load.org_id, "policy_applied", "load", str(load.id),
                     f"{load.internal_load_id}: " + "; ".join(applied), meta={"applied": applied})
    return issues
