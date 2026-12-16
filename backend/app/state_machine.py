"""Centralized load state machine. All status changes MUST go through transition()."""
from sqlalchemy.orm import Session
from .fields import LoadStatus as S
from .models import Load
from .services.activity import log_activity


class InvalidTransition(Exception):
    pass


TRANSITIONS: dict[str, set[str]] = {
    S.EMAIL_RECEIVED: {S.PROCESSING, S.IGNORED},
    S.PROCESSING: {S.EXTRACTION_COMPLETED, S.NEEDS_HUMAN_REVIEW, S.IGNORED},
    S.EXTRACTION_COMPLETED: {S.VALIDATION_IN_PROGRESS, S.DUPLICATE_DETECTED},
    S.VALIDATION_IN_PROGRESS: {S.READY_TO_POST, S.NEEDS_HUMAN_REVIEW, S.DUPLICATE_DETECTED},
    S.NEEDS_HUMAN_REVIEW: {S.VALIDATION_IN_PROGRESS, S.IGNORED, S.DUPLICATE_DETECTED},
    S.READY_TO_POST: {S.POSTING_IN_PROGRESS, S.VALIDATION_IN_PROGRESS, S.NEEDS_HUMAN_REVIEW},
    S.POSTING_IN_PROGRESS: {S.POSTED_SUCCESSFULLY, S.POSTING_FAILED, S.RETRY_PENDING},
    S.RETRY_PENDING: {S.POSTING_IN_PROGRESS, S.POSTING_FAILED, S.POSTED_SUCCESSFULLY, S.VALIDATION_IN_PROGRESS},
    S.POSTING_FAILED: {S.VALIDATION_IN_PROGRESS, S.READY_TO_POST, S.IGNORED, S.POSTED_SUCCESSFULLY},
    S.DUPLICATE_DETECTED: {S.VALIDATION_IN_PROGRESS, S.IGNORED},
    S.IGNORED: {S.VALIDATION_IN_PROGRESS},
    S.POSTED_SUCCESSFULLY: {S.IGNORED},  # only via delete-from-Truckstop
}


def can_transition(src: str, dst: str) -> bool:
    return dst in TRANSITIONS.get(src, set())


def transition(db: Session, load: Load, dst: str, *, actor: str = "system", reason: str = "") -> None:
    src = load.status
    if src == dst:
        return
    if not can_transition(src, dst):
        raise InvalidTransition(f"{src} -> {dst} is not allowed")
    load.status = dst
    if load.archived_at is not None and dst not in (S.IGNORED, S.DUPLICATE_DETECTED):
        load.archived_at = None  # reopened (re-posted, edited): back on the Loads list
    log_activity(db, load.org_id, "status_changed", "load", str(load.id),
                 f"{load.internal_load_id}: {src} -> {dst}" + (f" ({reason})" if reason else ""),
                 actor=actor, meta={"from": src, "to": dst, "reason": reason})
