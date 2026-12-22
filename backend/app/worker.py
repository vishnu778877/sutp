"""Background worker: python -m app.worker  (run any number of replicas)."""
import logging
import random
import threading
import time
from sqlalchemy import select
from .config import get_settings
from .db import session_scope
from .models import ConnectedEmailAccount, GmailMessage, utcnow
from .services import ai_status, jobs
from .services import orchestrator as orch
from .services.activity import notify, log_activity
from .services.gmail import service as gmail
from .services.gmail.client import GmailApiError, GmailAuthRevoked
from .services.llm.providers import LLMError

log = logging.getLogger("worker")


def handle_job(db, job) -> None:
    t, p = job.job_type, job.payload
    if t in ("process_message", "validate_load") and job.org_id is not None:
        from .services.pause import is_paused
        if is_paused(db, job.org_id):  # email processing paused: wait without calling the AI or using an attempt
            raise orch.JobDeferred(600, "email processing is paused")
    if t == "sync_account":
        acct = db.get(ConnectedEmailAccount, p["account_id"])
        if acct is None or acct.status not in ("CONNECTED", "ERROR"):
            return
        try:
            gmail.sync_account(db, acct)
            gmail.ensure_watch(db, acct)
        except GmailAuthRevoked:
            return  # already marked REVOKED + notified
        except GmailApiError as e:
            acct.status, acct.last_error = "ERROR", str(e)[:500]
            notify(db, acct.org_id, "integration", "Gmail sync problem", str(e)[:300], dedupe_key=f"gmail_sync:{acct.id}")
            raise
    elif t == "process_message":
        try:
            orch.process_message(db, p["message_id"])
        except LLMError as e:
            if not orch.is_transient_llm_error(e):
                raise
            # Rate limit / quota / outage on every configured AI provider (typical for free tiers during a burst of mail):
            # wait and try again later WITHOUT using up an attempt, so the email is never dead-lettered just for that.
            db.rollback()
            with session_scope() as s:
                msg = s.get(GmailMessage, p["message_id"])
                if msg is not None:
                    if ai_status.is_credit_error(e):  # out of credit: red banner + "top it up" notice, not "busy"
                        ai_status.mark_out_of_credit(s, msg.org_id, e)
                    else:
                        notify(s, msg.org_id, "integration", "AI provider busy - emails are queued",
                               f"The AI provider is rate-limited or unavailable ({str(e)[:160]}). Waiting emails are retried "
                               "automatically; nothing is lost.", dedupe_key="ai_busy")
            raise orch.JobDeferred(random.uniform(60, 180), f"AI provider busy: {e}"[:400])
        if job.org_id is not None:
            ai_status.clear_if_set(db, job.org_id)  # the AI answered: an "out of credit" banner goes away
    elif t == "validate_load":
        try:
            orch.validate_and_route(db, p["load_id"])
        except LLMError as e:
            if not orch.is_transient_llm_error(e):
                raise
            # the AI review agent is rate-limited: the load waits (unposted) and is re-checked later, no attempt used up
            db.rollback()
            if ai_status.is_credit_error(e) and job.org_id is not None:
                with session_scope() as s:
                    ai_status.mark_out_of_credit(s, job.org_id, e)
            raise orch.JobDeferred(random.uniform(60, 180), f"AI reviewer busy: {e}"[:400])
        db.commit()
        from .models import Load
        load = db.get(Load, p["load_id"])
        if load and load.status == "READY_TO_POST":
            jobs.enqueue(db, "post_load", {"load_id": p["load_id"]}, org_id=load.org_id, dedupe_key=f"post:{load.id}")
    elif t == "update_rate":
        db.commit()
        from .models import Load
        load = db.get(Load, p["load_id"])
        if load:
            orch.apply_rate_change(load.org_id, load.id, float(p["rate"]), p.get("from_load") or "a later email")
    elif t == "clear_posted":
        db.commit()
        from .services import daily_clear
        daily_clear.clear_one(job.org_id, p["load_id"])
    elif t == "clear_manual":
        db.commit()
        from .services import daily_clear
        daily_clear.clear_manual(job.org_id, p["cutoff"])
    elif t == "erase_loads":
        db.commit()
        from .services import erase
        erase.erase_all(job.org_id, bool(p.get("remove_live", True)), p.get("actor") or "admin")
    elif t == "post_load":
        db.commit()
        from .models import Load
        load = db.get(Load, p["load_id"])
        if load:
            orch.post_load(load.org_id, load.id, retry_attempt=bool(p.get("retry")))
    else:
        raise ValueError(f"unknown job type {t}")


def run_one(db_factory=None) -> bool:
    """Claim and run a single job. Returns True if a job was processed."""
    from .db import SessionLocal
    db = SessionLocal()
    try:
        job = jobs.claim(db)
        if job is None:
            db.commit()
            return False
        job_id = job.id
        db.commit()  # persist claim so other workers skip it
    finally:
        db.close()
    db = SessionLocal()
    try:
        from .models import BackgroundJob
        job = db.get(BackgroundJob, job_id)
        try:
            handle_job(db, job)
            jobs.complete(db, job)
            db.commit()
        except orch.JobDeferred as d:
            db.rollback()
            job = db.get(BackgroundJob, job_id)
            job.attempts = max(0, job.attempts - 1)
            job.status, job.locked_at, job.last_error = "PENDING", None, str(d)[:500]
            job.run_at = utcnow() + __import__("datetime").timedelta(seconds=d.delay)
            db.commit()
        except Exception as e:
            db.rollback()
            log.exception("job %s failed", job_id)
            job = db.get(BackgroundJob, job_id)
            jobs.fail(db, job, f"{type(e).__name__}: {e}")
            if job.status == "FAILED":
                _dead_letter(db, job, e)
            db.commit()
    finally:
        db.close()
    return True


def _dead_letter(db, job, err) -> None:
    if job.job_type == "process_message":
        msg = db.get(GmailMessage, job.payload["message_id"])
        if msg:
            msg.status, msg.error = "FAILED", str(err)[:500]
            notify(db, msg.org_id, "failed", "Email processing failed", f"'{msg.subject[:80]}': {err}"[:500],
                   dedupe_key=f"msgfail:{msg.id}")
            log_activity(db, msg.org_id, "email_failed", "email", str(msg.id), f"processing failed: {err}"[:500])
    elif job.job_type == "clear_posted" and job.org_id is not None:
        from .services import daily_clear
        daily_clear.failed(db, job.org_id, job.payload["load_id"], err)


def scheduler_tick() -> None:
    with session_scope() as db:
        gmail.schedule_due_syncs(db)
        orch.sweep_ready_loads(db)
        orch.recover_stuck_posts(db)
        jobs.recover_stale(db)
    with session_scope() as db:
        from .services import daily_clear
        daily_clear.schedule_due(db)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    s = get_settings()
    stop = threading.Event()

    def sched():
        while not stop.is_set():
            try:
                scheduler_tick()
            except Exception:
                log.exception("scheduler tick failed")
            stop.wait(s.scheduler_tick_seconds)

    try:
        from .db import session_scope
        from .services.env_defaults import seed_all_orgs
        with session_scope() as db:
            seed_all_orgs(db)
    except Exception:
        log.exception("could not apply env defaults")
    def loop():
        while True:
            try:
                if not run_one():
                    time.sleep(s.worker_poll_seconds)
            except Exception:
                log.exception("worker loop error")
                time.sleep(s.worker_poll_seconds)

    threading.Thread(target=sched, daemon=True).start()
    # Several job threads so a slow LLM call (up to a couple of minutes) never blocks mailbox polling or Truckstop posting.
    # Safe: jobs are claimed with FOR UPDATE SKIP LOCKED and the handlers lock the rows they change.
    for _ in range(max(1, s.worker_threads) - 1):
        threading.Thread(target=loop, daemon=True).start()
    log.info("worker started (%d job threads)", max(1, s.worker_threads))
    loop()


if __name__ == "__main__":
    main()
