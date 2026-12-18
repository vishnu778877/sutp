"""Mailbox sync for accounts connected via IMAP + app password (provider == "imap").
Mirrors gmail.service.sync_account: filter -> store message + attachments -> enqueue processing. Idempotent."""
import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ...models import ConnectedEmailAccount, GmailMessage, GmailSyncState, utcnow
from ...security import decrypt
from ..documents import choose_body
from ..jobs import enqueue
from ..rules import get_rules
from .imap_client import ImapAuthError, ImapError, ImapMailbox, parse_rfc822, stable_ids

log = logging.getLogger(__name__)
MAX_PER_SYNC = 200  # messages examined per folder per run; the rest continue on the next poll


def open_mailbox(account: ConnectedEmailAccount) -> ImapMailbox:
    return ImapMailbox(account.email, decrypt(account.refresh_token_enc))


def sync_imap_account(db: Session, account: ConnectedEmailAccount, mailbox: ImapMailbox | None = None) -> dict:
    from .service import _store_attachment, mark_revoked, passes_filters, sync_frequency
    stats = {"listed": 0, "new": 0, "skipped": 0}
    rules = get_rules(db, account.org_id)
    state = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == account.id))
    if state is None:
        state = GmailSyncState(org_id=account.org_id, account_id=account.id)
        db.add(state)
        db.flush()
    if not rules.get("gmail_monitoring_enabled", True) or (rules.get("processing") or {}).get("paused"):
        state.next_sync_at = utcnow() + timedelta(seconds=sync_frequency(account))
        return stats

    since = None
    if rules.get("processing_start_date"):
        try:
            since = datetime.fromisoformat(rules["processing_start_date"]).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    from .service import FIRST_READ_WINDOW, read_floor, with_read_floor
    rules = with_read_floor(account, rules, bool((account.config or {}).get("imap_state")))
    if since is None:
        since = utcnow() - FIRST_READ_WINDOW
    floor = read_floor(rules)  # resumed / first-read time: earlier mail is skipped (passes_filters checks the exact time)
    if floor and floor > since:
        since = floor
    folders = rules.get("label_filters") or ["INBOX"]
    imap_state = dict((account.config or {}).get("imap_state") or {})
    mb = mailbox or open_mailbox(account)
    ok_folders = 0
    try:
        with mb:
            for folder in folders:
                try:
                    validity = mb.select(folder)
                except ImapError as e:
                    log.warning("imap folder skipped: %s", e)
                    continue
                ok_folders += 1
                fs = imap_state.get(folder) or {}
                last_uid = int(fs.get("u", 0)) if fs.get("v") == validity else 0  # UIDVALIDITY changed -> rescan
                uids = [u for u in mb.search_uids(since) if u > last_uid]
                stats["listed"] += len(uids)
                batch = uids[:MAX_PER_SYNC]
                top = last_uid
                for uid in batch:
                    top = max(top, uid)
                    _ingest_one(db, account, mb, folder, validity, uid, rules, stats, passes_filters, _store_attachment)
                imap_state[folder] = {"v": validity, "u": top}
            if ok_folders == 0:
                raise ImapError("none of the configured folders could be opened")
    except ImapAuthError as e:
        mark_revoked(db, account, str(e))
        raise
    account.config = {**(account.config or {}), "imap_state": imap_state}
    state.last_sync_at = utcnow()
    state.next_sync_at = utcnow() + timedelta(seconds=sync_frequency(account))
    account.last_error = None
    if account.status == "ERROR":
        account.status = "CONNECTED"
    return stats


def _ingest_one(db, account, mb, folder, validity, uid, rules, stats, passes_filters, store_attachment) -> None:
    fallback = f"{folder}:{validity}:{uid}"
    hdr = mb.fetch_headers(uid)
    if hdr is None:
        return
    mid, _ = stable_ids(hdr["message_id"], "", "", fallback)
    if db.scalar(select(GmailMessage.id).where(GmailMessage.org_id == account.org_id, GmailMessage.gmail_message_id == mid)):
        return
    from .imap_client import _received
    if not passes_filters(rules, hdr["sender"], hdr["subject"], _received(hdr["date"])):
        stats["skipped"] += 1
        return
    raw = mb.fetch_message(uid)
    if raw is None:
        return
    parsed = parse_rfc822(raw, folder, fallback)
    body = choose_body(parsed["text_plain"], parsed["text_html"])
    msg = GmailMessage(org_id=account.org_id, account_id=account.id, gmail_message_id=parsed["id"],
                       gmail_thread_id=parsed["thread_id"], sender=parsed["sender"][:500], subject=parsed["subject"],
                       received_at=parsed["received_at"], label_ids=parsed["label_ids"], body_text=body, status="RECEIVED")
    try:
        with db.begin_nested():
            db.add(msg)
            db.flush()
    except IntegrityError:
        return  # concurrent worker or same mail seen in another folder
    for a in parsed["attachments"]:
        store_attachment(db, None, account, msg, parsed["id"], a)
    enqueue(db, "process_message", {"message_id": str(msg.id)}, org_id=account.org_id, dedupe_key=f"msg:{msg.id}")
    stats["new"] += 1
