"""Read-only simulation of the Posting Policy on a load: used by the load page panel and by the rule "Test" button.
Nothing here writes to the database or calls Truckstop."""
from sqlalchemy.orm import Session
from ..models import Load
from ..services.load_repo import field_meta, to_flat
from ..services.truckstop import service as ts_service
from ..services.truckstop.mapping import build_payload, merged_mapping
from ..services.truckstop.numbers import load_number
from ..services.validation import public_payload
from . import ai as policy_ai
from . import engine
from .enrich import SOURCE_PROFILE, SOURCE_RULE


def simulate(db: Session, load: Load, rules: list[dict]) -> dict:
    integ = ts_service.get_integration(db, load.org_id)
    mapping_cfg = integ.mapping_config if integ else None
    mapping = merged_mapping(mapping_cfg)
    flat = to_flat(load)
    ctx = engine.load_context(load, flat)
    matched = engine.matched_rules(rules, ctx, mapping)
    internal, _ = build_payload(flat, internal_load_id=load_number(db, load.org_id, load.internal_load_id, mapping_cfg or {}),
                                mapping_cfg=mapping_cfg, post_as_user_id=integ.post_as_user_id if integ else None)
    public, changes = public_payload(load, flat, internal, matched) if internal is not None else (None, [])
    cust = flat.get("all_in_rate") if flat.get("all_in_rate") is not None else flat.get("rate")
    prof = load.customer_profile
    if prof is not None and prof.post_without_rate:
        carrier, steps = None, [f"{prof.name}: posted without a rate (bids / RFQs)"]
    else:
        carrier, steps = engine.carrier_rate(cust, matched, prof.margin_pct if prof is not None else None,
                                             prof.name if prof is not None else "customer")
    stopped = any(r.get("stop") for r in matched)
    return {"matched": [{"id": r["id"], "name": r["name"]} for r in matched],
            "would_fill": [{"field": f, "value": v, "rule": r["name"]} for f, v, r in engine.fills(matched, ctx)],
            "customer_rate": cust, "carrier_rate": carrier, "rate_steps": steps, "changes": changes,
            "controls": engine.controls(matched, {"block", "review", "warning"}),
            "ai_rules": [] if stopped else [{"id": r["id"], "name": r["name"], "ai_condition": r["ai_condition"]}
                                            for r in engine.ai_candidates(rules, ctx, mapping)],
            "internal_payload": internal, "public_payload": public}


def load_view(db: Session, load: Load, policy: dict) -> dict:
    """Everything the load page shows about the policy."""
    meta = field_meta(db, load)
    flat = to_flat(load)
    filled = [{"field": k, "value": flat.get(k), "source": m["source"], "why": m.get("evidence")}
              for k, m in meta.items() if m.get("source") in (SOURCE_PROFILE, SOURCE_RULE)]
    p = load.customer_profile
    out = {"enabled": bool(policy.get("enabled")), "filled_by_policy": filled,
           "customer": {"id": str(p.id), "name": p.name, "operational_instructions": p.operational_instructions} if p else None}
    if policy.get("enabled"):
        out.update(simulate(db, load, policy.get("rules") or []))
    else:
        sim = simulate(db, load, [])
        out.update({k: sim[k] for k in ("customer_rate", "internal_payload")}, public_payload=sim["internal_payload"],
                   carrier_rate=sim["customer_rate"], matched=[], changes=[], controls=[], ai_rules=[], rate_steps=[],
                   would_fill=[])
    return out


def test_rule(db: Session, loads: list[Load], rules: list[dict], candidate: dict, llm=None) -> list[dict]:
    """Effect of adding/changing one rule, per load: before (current list) vs after (list with the candidate)."""
    without = [r for r in rules if r.get("id") != candidate["id"]]
    pos = next((i for i, r in enumerate(rules) if r.get("id") == candidate["id"]), None)
    with_c = list(without)
    with_c.insert(pos if pos is not None else len(with_c), candidate)
    out = []
    for l in loads:
        b, a = simulate(db, l, without), simulate(db, l, with_c)
        row = {"load_id": str(l.id), "internal_load_id": l.internal_load_id,
               "matches": any(m["id"] == candidate["id"] for m in a["matched"]),
               "rate_before": b["carrier_rate"], "rate_after": a["carrier_rate"],
               "changes_after": a["changes"],
               "controls": [c["message"] for c in a["controls"] if c.get("rule_id") == candidate["id"]],
               "would_fill": [f for f in a["would_fill"] if f["rule"] == candidate["name"]]}
        if candidate.get("ai_condition") and candidate.get("enabled", True):
            cand_ai = [r for r in a["ai_rules"] if r["id"] == candidate["id"]]
            if not cand_ai:
                row["ai"] = {"checked": False, "explanation": "Customer or conditions do not match, so the AI is not asked."}
            elif llm is None:
                row["ai"] = {"checked": False, "explanation": "No AI provider configured."}
            else:
                try:
                    v = policy_ai.judge(db, l, [candidate], llm)[0]
                    row["matches"] = v["is_true"]
                    row["ai"] = {"checked": True, "is_true": v["is_true"], "explanation": v["explanation"]}
                    if v["is_true"]:
                        row["controls"] = [i["message"] for i in policy_ai.ai_issues([v])]
                except Exception as e:  # noqa: BLE001 - a test must never fail the page
                    row["ai"] = {"checked": False, "explanation": f"AI error: {str(e)[:200]}"}
        out.append(row)
    return out
