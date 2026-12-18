"""DB-backed job queue (the `background_jobs` table). Workers claim jobs with SELECT ... FOR UPDATE SKIP LOCKED, so any
number of workers can run concurrently without double-processing. Partial unique index on dedupe_key prevents
queueing the same logical job twice while one is pending/running."""
import logging
from datetime import timedelta
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ..models import BackgroundJob, utcnow

log = logging.getLogger(__name__)
STALE_LOCK = timedelta(minutes=10)


def enqueue(db: Session, job_type: str, payload: dict, *, org_id=None, delay_seconds: float = 0, dedupe_key: str | None = None,
            max_attempts: int = 5) -> BackgroundJob | None:
    job = BackgroundJob(job_type=job_type, payload=payload, org_id=org_id, dedupe_key=dedupe_key, max_attempts=max_attempts,
                        run_at=utcnow() + timedelta(seconds=delay_seconds))
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:
        return None  # an equivalent job is already pending/running
    return job


def claim(db: Session) -> BackgroundJob | None:
    now = utcnow()
    job = db.scalar(select(BackgroundJob).where(BackgroundJob.status == "PENDING", BackgroundJob.run_at <= now)
                    # mailbox syncs first: they take a second, and must not wait behind a long queue of AI work
                    .order_by((BackgroundJob.job_type != "sync_account"), BackgroundJob.run_at)
                    .limit(1).with_for_update(skip_locked=True))
    if job is None:
        return None
    job.status = "RUNNING"
    job.locked_at = now
    job.attempts += 1
    db.flush()
    return job


def complete(db: Session, job: BackgroundJob) -> None:
    job.status = "DONE"
    job.locked_at = None
    job.last_error = None


def fail(db: Session, job: BackgroundJob, error: str, *, retry_in: float | None = None) -> None:
    job.last_error = error[:2000]
    job.locked_at = None
    if job.attempts >= job.max_attempts:
        job.status = "FAILED"
    else:
        job.status = "PENDING"
        job.run_at = utcnow() + timedelta(seconds=retry_in if retry_in is not None else min(2 ** job.attempts * 15, 900))


def recover_stale(db: Session) -> int:
    res = db.execute(update(BackgroundJob).where(BackgroundJob.status == "RUNNING",
                                                  BackgroundJob.locked_at < utcnow() - STALE_LOCK)
                     .values(status="PENDING", locked_at=None))
    return res.rowcount or 0
