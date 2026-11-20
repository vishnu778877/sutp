import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..models import ActivityLog, Notification
from ..services.rules import get_rules


def log_activity(db: Session, org_id, action: str, entity_type: str, entity_id: str | None, message: str,
                 *, actor: str = "system", meta: dict | None = None) -> None:
    db.add(ActivityLog(org_id=org_id, action=action, entity_type=entity_type, entity_id=entity_id,
                       message=message[:2000], actor=actor, meta=meta or {}))


# kind -> rule key
_KIND_RULE = {"posted": "posted", "review": "review", "failed": "failed", "duplicate": "duplicate",
              "gmail_auth": "integration", "truckstop_auth": "integration", "integration": "integration"}


def notify(db: Session, org_id, kind: str, title: str, message: str = "", *, load_id=None,
           dedupe_key: str | None = None) -> None:
    """In-app notification. Honors rule toggles; de-duplicates by key so we never spam."""
    rules = get_rules(db, org_id)
    if not rules.get("notify_in_app", {}).get(_KIND_RULE.get(kind, "integration"), True):
        return
    if dedupe_key:
        exists = db.scalar(select(Notification.id).where(
            Notification.org_id == org_id, Notification.dedupe_key == dedupe_key, Notification.read.is_(False)))
        if exists:
            return
    db.add(Notification(org_id=org_id, kind=kind, title=title[:200], message=message[:2000],
                        load_id=load_id if isinstance(load_id, uuid.UUID) or load_id is None else uuid.UUID(str(load_id)),
                        dedupe_key=dedupe_key))
    email_cfg = rules.get("notify_email", {})
    if email_cfg.get("enabled") and kind in ("review", "failed", "gmail_auth", "truckstop_auth", "integration"):
        from .mailer import send_email_async
        send_email_async(email_cfg.get("recipients", []), f"[Automate] {title}", message)
