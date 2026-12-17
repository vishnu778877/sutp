"""Platform owner only: AI cost tracking."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from ..db import get_db
from ..services import ai_usage
from ..services.activity import log_activity
from ..services.rules import get_rules, save_rules
from .deps import Ctx, owner_ctx

router = APIRouter(tags=["admin"])


def _prices(db, org_id) -> dict:
    return {**ai_usage.DEFAULT_PRICES, **(get_rules(db, org_id).get("ai_prices") or {})}


@router.get("/admin/ai-usage")
def usage(days: int = Query(30, ge=1, le=366), ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    return ai_usage.report(db, ctx.org_id, _prices(db, ctx.org_id), days)


@router.put("/admin/ai-prices")
def set_prices(body: dict, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    """{model: {"input": USD per 1M, "output": USD per 1M}}; a model set to null goes back to the built-in price (if any)."""
    cur = dict(get_rules(db, ctx.org_id).get("ai_prices") or {})
    for model, p in body.items():
        model = str(model).strip()[:100]
        if not model:
            continue
        if p is None:
            cur.pop(model, None)
            continue
        try:
            inp, out = float(p["input"]), float(p["output"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, f"{model}: input and output prices (USD per 1M tokens) are required")
        if not (0 <= inp < 1000 and 0 <= out < 1000):
            raise HTTPException(422, f"{model}: prices must be between 0 and 1000 USD per 1M tokens")
        cur[model] = {"input": inp, "output": out}
    save_rules(db, ctx.org_id, {"ai_prices": cur})
    log_activity(db, ctx.org_id, "ai_prices_updated", "integration", None, "AI prices updated: " + ", ".join(sorted(body)),
                 actor=ctx.actor)
    return _prices(db, ctx.org_id)
