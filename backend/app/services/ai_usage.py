"""AI cost tracking: every AI call's tokens, by person (whose email / load it was for), model and purpose.

The AI client records each successful call itself (LLMClient._post), so nothing that calls the AI can be missed. Who and
why come from a context set around the work (`scope`): reading an email is charged to the person whose mailbox it arrived
in, checking a load to the load's owner, the policy assistant to whoever used it. Cost is worked out when the report is
read, from per-model prices the platform owner keeps up to date (Settings: rules key "ai_prices", USD per 1M tokens), so a
price correction applies to past days too. Gemini's "thinking" tokens are billed as output."""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import func, select
from ..db import session_scope
from ..models import AIUsage, OrganizationMember, User

log = logging.getLogger(__name__)
_scope: ContextVar[dict | None] = ContextVar("ai_scope", default=None)
TZ = ZoneInfo("America/Phoenix")  # the company's day (matches the end-of-day clear)

# Known list prices (USD per 1M tokens), used until the platform owner sets their own on the AI Usage page.
DEFAULT_PRICES = {
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
}


@contextmanager
def scope(user_id=None, purpose: str | None = None):
    """Charge AI calls made inside to this person / purpose (inner scopes keep what they do not set)."""
    cur = _scope.get() or {}
    tok = _scope.set({"user_id": user_id if user_id is not None else cur.get("user_id"),
                      "purpose": purpose or cur.get("purpose")})
    try:
        yield
    finally:
        _scope.reset(tok)


def tokens_from(provider: str, body: dict) -> tuple[int, int, int]:
    """(input, output, thinking) from a provider's JSON response."""
    if not isinstance(body, dict):
        return 0, 0, 0
    if provider == "gemini":
        u = body.get("usageMetadata") or {}
        return int(u.get("promptTokenCount") or 0), int(u.get("candidatesTokenCount") or 0), int(u.get("thoughtsTokenCount") or 0)
    u = body.get("usage") or {}
    if provider == "anthropic":
        inp = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
        return inp, int(u.get("output_tokens") or 0), 0
    return int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), 0  # OpenAI: reasoning is inside completion


def record(org_id, provider: str, model: str, body: dict) -> None:
    """Store one call (its own short transaction, so a rollback of the caller's work never loses it). Never raises."""
    if org_id is None:
        return
    try:
        inp, out, think = tokens_from(provider, body)
        sc = _scope.get() or {}
        with session_scope() as db:
            db.add(AIUsage(org_id=org_id, user_id=sc.get("user_id"), provider=provider, model=model,
                           purpose=(sc.get("purpose") or "other")[:40], input_tokens=inp, output_tokens=out, thinking_tokens=think))
    except Exception:  # tracking must never break the AI work itself
        log.exception("could not record AI usage")


def price_of(prices: dict, model: str) -> dict | None:
    p = prices.get(model)
    if p is None:  # "gemini-2.5-flash-preview-xx" -> the longest known prefix
        best = max((k for k in prices if model.startswith(k)), key=len, default=None)
        p = prices.get(best) if best else None
    return p if p and p.get("input") is not None and p.get("output") is not None else None


def cost(prices: dict, model: str, inp: int, out: int, think: int) -> float | None:
    p = price_of(prices, model)
    if p is None:
        return None
    return (inp * float(p["input"]) + (out + think) * float(p["output"])) / 1_000_000


def report(db, org_id, prices: dict, days: int = 30) -> dict:
    """Per day (company time) x person x model, plus per-person totals for today / 7 days / the whole period."""
    now = datetime.now(TZ)
    start_day = (now - timedelta(days=days - 1)).date()
    start = datetime.combine(start_day, datetime.min.time(), TZ).astimezone(timezone.utc)
    day = func.date(func.timezone("America/Phoenix", AIUsage.created_at))
    rows = db.execute(select(day, AIUsage.user_id, AIUsage.model, AIUsage.purpose, func.count(),
                             func.sum(AIUsage.input_tokens), func.sum(AIUsage.output_tokens), func.sum(AIUsage.thinking_tokens))
                      .where(AIUsage.org_id == org_id, AIUsage.created_at >= start)
                      .group_by(day, AIUsage.user_id, AIUsage.model, AIUsage.purpose)).all()
    names = {u.id: (u.full_name or u.email) for u in db.scalars(select(User).join(
        OrganizationMember, OrganizationMember.user_id == User.id).where(OrganizationMember.org_id == org_id))}
    today, week = now.date(), (now - timedelta(days=6)).date()
    people, daily, models, unpriced = {}, {}, set(), set()
    for d, uid, model, purpose, calls, inp, out, think in rows:
        inp, out, think = int(inp or 0), int(out or 0), int(think or 0)
        c = cost(prices, model, inp, out, think)
        models.add(model)
        if c is None:
            unpriced.add(model)
        key = str(uid) if uid else ""
        p = people.setdefault(key, {"user_id": key or None, "name": names.get(uid, "Former user") if uid else "Shared / system",
                                    "today": 0.0, "week": 0.0, "period": 0.0, "calls": 0, "input": 0, "output": 0, "thinking": 0,
                                    "by_purpose": {}})
        cc = c or 0.0
        p["period"] += cc
        p["week"] += cc if d >= week else 0
        p["today"] += cc if d == today else 0
        p["calls"] += calls
        p["input"] += inp
        p["output"] += out
        p["thinking"] += think
        p["by_purpose"][purpose] = p["by_purpose"].get(purpose, 0.0) + cc
        dk = (d.isoformat(), key)
        e = daily.setdefault(dk, {"date": d.isoformat(), "user_id": key or None, "name": p["name"], "calls": 0, "input": 0,
                                  "output": 0, "thinking": 0, "cost": 0.0})
        e["calls"] += calls
        e["input"] += inp
        e["output"] += out
        e["thinking"] += think
        e["cost"] += cc
    total = {k: sum(p[k] for p in people.values()) for k in ("today", "week", "period")}
    return {"days": days, "people": sorted(people.values(), key=lambda p: -p["period"]),
            "daily": sorted(daily.values(), key=lambda e: (e["date"], e["name"]), reverse=True),
            "total": total, "models": sorted(models), "unpriced_models": sorted(unpriced), "prices": prices}
