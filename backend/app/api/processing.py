"""Pause / resume email processing (Settings page)."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from ..db import get_db
from ..services import pause as svc
from .deps import Ctx, admin_ctx, current_ctx

router = APIRouter(tags=["processing"])


def _view(db, org_id) -> dict:
    from ..services.rules import get_rules
    rules = get_rules(db, org_id)
    st = svc.state_from_rules(rules)
    return {"paused": st["paused"], "paused_at": st["paused_at"], "paused_by": st["paused_by"],
            "resume_from": st["resume_from"], "waiting_emails": svc.waiting(db, org_id),
            "ai_outage": rules.get("ai_outage") or None}


@router.get("/processing")
def processing_get(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    return _view(db, ctx.org_id)


@router.post("/processing/pause")
def processing_pause(ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    svc.pause(db, ctx.org_id, ctx.actor)
    db.commit()
    return _view(db, ctx.org_id)


class ResumeIn(BaseModel):
    # paused: everything since the pause | now: only new emails | since: emails received from `since` on
    mode: Literal["paused", "now", "since"]
    since: datetime | None = None


@router.post("/processing/resume")
def processing_resume(body: ResumeIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    if body.mode == "paused":
        start = None
    elif body.mode == "now":
        start = now
    else:
        if body.since is None:
            raise HTTPException(422, "Choose the time to start from.")
        start = body.since if body.since.tzinfo else body.since.replace(tzinfo=timezone.utc)
        if start > now + timedelta(minutes=1):
            raise HTTPException(422, "The start time cannot be in the future.")
    out = svc.resume(db, ctx.org_id, ctx.actor, start)
    db.commit()
    return {**_view(db, ctx.org_id), "skipped": out["skipped"]}
