"""Pause / resume email processing for an organization, to save AI tokens when the application is not needed.

While paused: inboxes are not fetched, and queued emails/validations wait without calling the AI (no attempt used).
Loads that are already valid can still be posted (no AI involved), and people can still work on loads by hand.

On resume the person chooses where processing starts again:
  - "paused": everything that arrived since the pause is fetched and processed (nothing skipped)
  - "now":    only emails arriving from now on
  - a time:   emails received from that time on (e.g. one hour before now)
Emails received before the chosen start that are already stored but not yet processed are marked IGNORED (skipped)
and never reach the AI; emails before it that are still in the inbox are not fetched."""
from datetime import datetime, timezone
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from ..models import BackgroundJob, GmailMessage
from .activity import log_activity
from .rules import get_rules, save_rules

KEY = "processing"
DEFAULT = {"paused": False, "paused_at": None, "paused_by": None, "resume_from": None}
SKIP_NOTE = "Skipped: arrived before the start time chosen when email processing was resumed"


def _parse(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def state_from_rules(rules: dict) -> dict:
    return {**DEFAULT, **(rules.get(KEY) or {})}


def get_state(db: Session, org_id) -> dict:
    return state_from_rules(get_rules(db, org_id))


def is_paused(db: Session, org_id) -> bool:
    return bool(get_state(db, org_id)["paused"])


def resume_floor(rules: dict) -> datetime | None:
    """Emails received before this moment are not fetched (set when processing was resumed from a chosen time)."""
    return _parse(state_from_rules(rules).get("resume_from"))


def waiting(db: Session, org_id) -> int:
    return db.scalar(select(func.count()).select_from(GmailMessage)
                     .where(GmailMessage.org_id == org_id, GmailMessage.status == "RECEIVED")) or 0


def pause(db: Session, org_id, actor: str) -> dict:
    st = get_state(db, org_id)
    if st["paused"]:
        return st
    now = datetime.now(timezone.utc)
    st = {**st, "paused": True, "paused_at": now.isoformat(), "paused_by": actor}
    save_rules(db, org_id, {KEY: st})
    log_activity(db, org_id, "processing_paused", "organization", str(org_id),
                 "Email processing paused: inboxes are not fetched and no AI is used until it is resumed", actor=actor)
    return st


def resume(db: Session, org_id, actor: str, start: datetime | None) -> dict:
    """start=None: process everything since the pause. Otherwise only emails received at or after `start`."""
    st = get_state(db, org_id)
    now = datetime.now(timezone.utc)
    if start is not None:
        start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        start = min(start, now)
    skipped = 0
    if start is not None:
        msgs = list(db.scalars(select(GmailMessage).where(GmailMessage.org_id == org_id, GmailMessage.status == "RECEIVED",
                                                          GmailMessage.received_at < start)))
        for m in msgs:
            m.status, m.error = "IGNORED", SKIP_NOTE
        ids = [str(m.id) for m in msgs]
        if ids:
            db.execute(update(BackgroundJob).where(BackgroundJob.job_type == "process_message",
                                                   BackgroundJob.status.in_(["PENDING", "RUNNING"]),
                                                   BackgroundJob.payload["message_id"].astext.in_(ids))
                       .values(status="DONE", last_error=SKIP_NOTE, locked_at=None))
        skipped = len(ids)
    st = {**st, "paused": False, "paused_at": None, "paused_by": None,
          "resume_from": start.isoformat() if start is not None else st.get("resume_from")}
    save_rules(db, org_id, {KEY: st})
    when = "everything since the pause" if start is None else f"emails received from {start.isoformat(timespec='minutes')} UTC"
    log_activity(db, org_id, "processing_resumed", "organization", str(org_id),
                 f"Email processing resumed: {when}" + (f"; {skipped} earlier unprocessed email(s) skipped" if skipped else ""),
                 actor=actor, meta={"start": start.isoformat() if start else None, "skipped": skipped})
    return {**st, "skipped": skipped}
