"""Posting Policy module endpoints: on/off, the rule list, Build with AI, Test, customer database, per-load view."""
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import CustomerProfile, Load
from ..policy import ai as policy_ai
from ..policy import customers as cust
from ..policy import preview
from ..policy.schema import catalog, describe
from ..policy.settings import clean_rules, get_policy, save_policy
from ..services.activity import log_activity
from ..services.llm.factory import NoLLMConfigured, active_llm
from ..services.llm.providers import LLMError
from ..services.load_repo import load_by_id
from .deps import Ctx, admin_ctx, current_ctx, member_ctx

router = APIRouter(tags=["policy"])


def _names(db, org_id) -> dict:
    return {str(i): n for i, n in db.execute(select(CustomerProfile.id, CustomerProfile.name)
                                             .where(CustomerProfile.org_id == org_id)).all()}


def _out(db, org_id, policy: dict) -> dict:
    names = _names(db, org_id)
    return {"enabled": bool(policy.get("enabled")),
            "rules": [{**r, "summary": describe(r, names)} for r in policy.get("rules") or []]}


# ===================================================== policy + rules
@router.get("/policy")
def policy_get(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    return _out(db, ctx.org_id, get_policy(db, ctx.org_id))


@router.get("/policy/catalog")
def policy_catalog(ctx: Ctx = Depends(current_ctx)):
    return catalog()


class EnabledIn(BaseModel):
    enabled: bool


@router.put("/policy/enabled")
def policy_enabled(body: EnabledIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    out = save_policy(db, ctx.org_id, {"enabled": body.enabled})
    log_activity(db, ctx.org_id, "policy_updated", "policy", None,
                 f"Posting policy switched {'ON' if body.enabled else 'OFF'}", actor=ctx.actor)
    return _out(db, ctx.org_id, out)


@router.put("/policy/rules")
def policy_rules(body: list[dict], ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    """Replace the whole ordered rule list (the screen sends it after any add / edit / delete / reorder)."""
    try:
        rules = clean_rules(body)
    except ValueError as e:
        raise HTTPException(422, str(e))
    known = set(_names(db, ctx.org_id))
    for r in rules:
        bad = [c for c in r["customer_ids"] if c not in known]
        if bad:
            raise HTTPException(422, f"Rule '{r['name']}' refers to a customer that does not exist.")
    before = get_policy(db, ctx.org_id).get("rules") or []
    out = save_policy(db, ctx.org_id, {"rules": rules})
    b, a = {r["id"]: r for r in before}, {r["id"]: r for r in rules}
    summary = [f"added '{a[i]['name']}'" for i in a if i not in b]
    summary += [f"deleted '{b[i]['name']}'" for i in b if i not in a]
    summary += [f"changed '{a[i]['name']}'" for i in a if i in b and a[i] != b[i]]
    if [r["id"] for r in before if r["id"] in a] != [r["id"] for r in rules if r["id"] in b]:
        summary.append("reordered")
    if summary:
        log_activity(db, ctx.org_id, "policy_rules_updated", "policy", None, "Policy rules: " + "; ".join(summary)[:1500],
                     actor=ctx.actor, meta={"before": before, "after": rules})
    return _out(db, ctx.org_id, out)


def _llm(db, org_id):
    try:
        return active_llm(db, org_id)[0]
    except NoLLMConfigured as e:
        raise HTTPException(409, str(e))


class BuildIn(BaseModel):
    instruction: str = Field(min_length=3, max_length=2000)
    current: dict | None = None  # an existing rule to change ("make it 3% instead")


@router.post("/policy/rules/build")
def policy_build(body: BuildIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    """Build with AI: plain English -> a structured rule for a person to check. Saves nothing."""
    from ..services import ai_usage
    try:
        with ai_usage.scope(ctx.user.id, "policy assistant"):
            return policy_ai.build_rule(db, ctx.org_id, body.instruction, _llm(db, ctx.org_id), body.current)
    except LLMError as e:
        raise HTTPException(502, f"The AI could not build the rule: {str(e)[:200]}")


class TestIn(BaseModel):
    rule: dict
    load_ids: list[str] = Field(default_factory=list, max_length=10)


@router.post("/policy/rules/test")
def policy_test(body: TestIn, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    """What this rule would change on real loads (chosen ones, or the 5 most recent). Changes nothing."""
    try:
        rule = clean_rules([body.rule])[0]
    except ValueError as e:
        raise HTTPException(422, str(e))
    if body.load_ids:
        loads = [l for l in (load_by_id(db, ctx.org_id, i) for i in body.load_ids) if l is not None]
    else:
        loads = list(db.scalars(select(Load).where(Load.org_id == ctx.org_id, Load.extraction_status == "COMPLETED")
                                .order_by(Load.created_at.desc()).limit(5)))
    if not loads:
        raise HTTPException(404, "No loads to test the rule on yet.")
    llm = None
    if rule.get("ai_condition"):
        try:
            llm = active_llm(db, ctx.org_id)[0]
        except NoLLMConfigured:
            llm = None
    from ..services import ai_usage
    with ai_usage.scope(ctx.user.id, "policy assistant"):
        out = preview.test_rule(db, loads, get_policy(db, ctx.org_id).get("rules") or [], rule, llm)
    db.rollback()  # a test never changes anything
    return {"summary": describe(rule, _names(db, ctx.org_id)), "results": out}


# ===================================================== customer database
class CustomerIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    sender_emails: list[str] | None = None
    email_domains: list[str] | None = None
    aliases: list[str] | None = None
    default_equipment_type: str | None = None
    default_equipment_requirements: str | None = None
    default_commodity: str | None = None
    default_weight_lbs: int | None = None
    same_day_pickup: bool | None = None
    pickup_cutoff: str | None = Field(default=None, max_length=10)
    operational_instructions: str | None = None
    carrier_notes: str | None = None
    margin_pct: float | None = None
    post_without_rate: bool | None = None


def _normalized(body: CustomerIn) -> dict:
    try:
        data = cust.normalize(body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if data.get("same_day_pickup") is None:
        data.pop("same_day_pickup", None)
    if "post_without_rate" in data and body.post_without_rate is None:
        data.pop("post_without_rate")  # the column is NOT NULL: absent/null means "leave as is"
    return data


@router.get("/customers")
def customers_list(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    rows = db.scalars(select(CustomerProfile).where(CustomerProfile.org_id == ctx.org_id).order_by(func.lower(CustomerProfile.name)))
    counts = dict(db.execute(select(Load.customer_profile_id, func.count()).where(Load.org_id == ctx.org_id,
                                                                                  Load.customer_profile_id.isnot(None))
                             .group_by(Load.customer_profile_id)).all())
    rules = get_policy(db, ctx.org_id).get("rules") or []
    return [{**cust.as_dict(r), "load_count": counts.get(r.id, 0),
             "rules": [x["name"] for x in rules if str(r.id) in (x.get("customer_ids") or [])]} for r in rows]


def _customer(db, ctx, cid) -> CustomerProfile:
    try:
        row = db.get(CustomerProfile, uuid.UUID(cid))
    except ValueError:
        row = None
    if row is None or row.org_id != ctx.org_id:
        raise HTTPException(404, "customer not found")
    return row


def _save(db, ctx, row: CustomerProfile, data: dict, created: bool):
    if not (data.get("name") or row.name or "").strip():
        raise HTTPException(422, "name is required")
    before = cust.as_dict(row) if not created else {}
    for k, v in data.items():
        setattr(row, k, v)
    row.updated_by = ctx.actor
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"A customer named '{data.get('name')}' already exists.")
    after = cust.as_dict(row)
    changed = [k for k in cust.EDITABLE if before.get(k) != after.get(k)]
    log_activity(db, ctx.org_id, "customer_created" if created else "customer_updated", "customer", str(row.id),
                 f"Customer {row.name} " + ("created" if created else "updated: " + (", ".join(changed) or "no changes")),
                 actor=ctx.actor, meta={"before": {k: before.get(k) for k in changed}, "after": {k: after.get(k) for k in changed}})
    return after


@router.post("/customers")
def customers_create(body: CustomerIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    data = _normalized(body)
    row = CustomerProfile(org_id=ctx.org_id, name=data.get("name") or "")
    db.add(row)
    return _save(db, ctx, row, data, True)


@router.put("/customers/{cid}")
def customers_update(cid: str, body: CustomerIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    row = _customer(db, ctx, cid)
    return _save(db, ctx, row, _normalized(body), False)


@router.delete("/customers/{cid}")
def customers_delete(cid: str, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    row = _customer(db, ctx, cid)
    in_rules = [r["name"] for r in get_policy(db, ctx.org_id).get("rules") or [] if cid in (r.get("customer_ids") or [])]
    if in_rules:
        raise HTTPException(409, f"{row.name} is used by these policy rules: {', '.join(in_rules)}. Change those rules first.")
    name, snapshot = row.name, cust.as_dict(row)
    db.delete(row)
    log_activity(db, ctx.org_id, "customer_deleted", "customer", cid, f"Customer {name} deleted", actor=ctx.actor,
                 meta={"before": snapshot})
    return {"ok": True}


# ===================================================== per-load view
@router.get("/loads/{load_id}/policy")
def load_policy(load_id: str, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    """What the policy did / does to this load and exactly what carriers see, next to the internal data."""
    load = load_by_id(db, ctx.org_id, load_id)
    if load is None or not (ctx.sees_all or load.owner_user_id == ctx.user.id):
        raise HTTPException(404, "load not found")
    out = preview.load_view(db, load, get_policy(db, ctx.org_id))
    db.rollback()
    return out
