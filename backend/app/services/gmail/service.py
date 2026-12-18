"""Gmail account lifecycle + mailbox synchronization."""
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ...config import get_settings
from ...models import (ConnectedEmailAccount, GmailAttachment, GmailMessage, GmailSyncState, utcnow)
from ...security import decrypt, encrypt
from ..activity import log_activity, notify
from ..documents import SUPPORTED_EXT, effective_filename, get_storage, make_storage_key
from ..jobs import enqueue
from ..rules import get_rules
from .client import GmailApiError, GmailAuthRevoked, GmailClient, GmailRateLimited, parse_message, sha256

log = logging.getLogger(__name__)
MIN_SYNC_SECONDS = 5
DEFAULT_SYNC_SECONDS = max(MIN_SYNC_SECONDS, get_settings().gmail_poll_seconds)
MAX_FETCH_PER_SYNC = 100  # messages downloaded per sync run: keeps a first sync / catch-up under Google's per-minute quota
RATE_LIMIT_WAIT = timedelta(seconds=60)
READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
NO_READ_PERMISSION = ("Google did not give permission to read this mailbox. Sign out, sign in again with Google and tick "
                      "the box that lets the app read your email.")


def can_read(account) -> bool:
    """False only when Google told us which permissions were granted and reading mail is not one of them."""
    granted = (account.scopes or "").split()
    return account.provider != "gmail" or not granted or READ_SCOPE in granted


FIRST_READ_WINDOW = timedelta(hours=3)  # a newly connected mailbox reads only its last 3 hours, not its history


def with_read_floor(account, rules: dict, has_cursor: bool) -> dict:
    """A mailbox's first sync starts 3 hours back (saved on the account as read_from, so later syncs never go further
    back, whatever the processing start date). Mailboxes that were already reading are left as they are."""
    cfg = dict(account.config or {})
    if not cfg.get("read_from") and not has_cursor:
        cfg["read_from"] = (utcnow() - FIRST_READ_WINDOW).isoformat()
        account.config = cfg
    return {**rules, "_read_from": cfg["read_from"]} if cfg.get("read_from") else rules


def read_floor(rules: dict) -> datetime | None:
    """The latest of: resumed-from time, and this mailbox's read_from."""
    floors = [f for f in (_resume_floor(rules),) if f]
    if rules.get("_read_from"):
        floors.append(datetime.fromisoformat(rules["_read_from"]))
    return max(floors) if floors else None


RESCAN_OVERLAP = timedelta(hours=1)  # each poll re-lists this much history so late-indexed mail is never missed


class DbTokenStore:
    def __init__(self, db: Session, account: ConnectedEmailAccount):
        self.db, self.account = db, account
        from .oauth_config import get_creds
        self.creds = get_creds(db, account.org_id)  # the org's UI-configured client, else env

    @property
    def refresh_token(self):
        return decrypt(self.account.refresh_token_enc)

    @property
    def access_token(self):
        return decrypt(self.account.access_token_enc) if self.account.access_token_enc else None

    @property
    def expires_at(self):
        return self.account.access_token_expires_at

    def update(self, token, expires_at):
        self.account.access_token_enc = encrypt(token)
        self.account.access_token_expires_at = expires_at
        self.db.flush()


def client_for(db: Session, account, http=None) -> GmailClient:
    return GmailClient(DbTokenStore(db, account), http=http)


def sync_frequency(account) -> int:
    return max(MIN_SYNC_SECONDS, int((account.config or {}).get("sync_frequency_seconds") or DEFAULT_SYNC_SECONDS))


def get_account(db: Session, org_id, user_id=None) -> ConnectedEmailAccount | None:
    """This person's mailbox (or, without user_id / when they have none, the organization's unassigned one)."""
    q = select(ConnectedEmailAccount).where(ConnectedEmailAccount.org_id == org_id).order_by(ConnectedEmailAccount.created_at.desc())
    if user_id is not None:
        own = db.scalar(q.where(ConnectedEmailAccount.user_id == user_id).limit(1))
        if own is not None:
            return own
        return db.scalar(q.where(ConnectedEmailAccount.user_id.is_(None)).limit(1))
    return db.scalar(q.limit(1))


def connect_account(db: Session, org_id, email: str, token_data: dict, user_id=None) -> ConnectedEmailAccount:
    acct = db.scalar(select(ConnectedEmailAccount).where(ConnectedEmailAccount.org_id == org_id,
                                                         ConnectedEmailAccount.email == email))
    refresh = token_data.get("refresh_token")
    if acct is None or acct.provider != "gmail":  # new account, or switching an IMAP account to Google sign-in
        if not refresh:
            raise GmailApiError("Google did not return a refresh token; remove the app's access in your Google account and retry.")
        if acct is None:
            acct = ConnectedEmailAccount(org_id=org_id, email=email, config={})
            db.add(acct)
        acct.provider = "gmail"
        acct.config = {k: v for k, v in (acct.config or {}).items() if k != "imap_state"}
    if user_id is not None:
        acct.user_id = user_id
    if refresh:
        acct.refresh_token_enc = encrypt(refresh)
    acct.access_token_enc = encrypt(token_data["access_token"])
    acct.access_token_expires_at = utcnow() + timedelta(seconds=int(token_data.get("expires_in", 3600)))
    acct.scopes = token_data.get("scope", "")
    acct.status = "CONNECTED" if can_read(acct) else "ERROR"
    acct.last_error = None if can_read(acct) else NO_READ_PERMISSION
    db.flush()
    st = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == acct.id))
    if st is None:
        db.add(GmailSyncState(org_id=org_id, account_id=acct.id, next_sync_at=utcnow()))
    else:
        st.next_sync_at = utcnow()
    retire_other_accounts(db, org_id, acct.id, acct.user_id)
    log_activity(db, org_id, "gmail_connected", "integration", str(acct.id), f"Gmail connected (Google sign-in): {email}")
    enqueue(db, "sync_account", {"account_id": str(acct.id)}, org_id=org_id, dedupe_key=f"sync:{acct.id}")
    return acct


def connect_imap_account(db: Session, org_id, email: str, app_password: str, user_id=None) -> ConnectedEmailAccount:
    """Store an IMAP (app password) connection. The password is kept Fernet-encrypted in `refresh_token_enc`
    (that column holds the account's long-lived credential: a refresh token for provider=gmail, the app password for imap)."""
    acct = db.scalar(select(ConnectedEmailAccount).where(ConnectedEmailAccount.org_id == org_id,
                                                         ConnectedEmailAccount.email == email))
    if acct is None:
        acct = ConnectedEmailAccount(org_id=org_id, email=email, config={})
        db.add(acct)
    acct.provider = "imap"
    if user_id is not None:
        acct.user_id = user_id
    acct.refresh_token_enc = encrypt(app_password)
    acct.access_token_enc = None
    acct.access_token_expires_at = None
    acct.scopes = "imap:read-only"
    acct.status = "CONNECTED"
    acct.last_error = None
    acct.watch_expiration = None
    acct.config = {**(acct.config or {}), "imap_state": {}}
    db.flush()
    st = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == acct.id))
    if st is None:
        db.add(GmailSyncState(org_id=org_id, account_id=acct.id, next_sync_at=utcnow()))
    else:
        st.next_sync_at = utcnow()
    retire_other_accounts(db, org_id, acct.id, acct.user_id)
    log_activity(db, org_id, "gmail_connected", "integration", str(acct.id), f"Gmail connected (IMAP app password): {email}")
    enqueue(db, "sync_account", {"account_id": str(acct.id)}, org_id=org_id, dedupe_key=f"sync:{acct.id}")
    return acct


def retire_other_accounts(db: Session, org_id, keep_id, user_id=None) -> None:
    """One active mailbox per person: connecting a new one (either method) disconnects that person's others (or, for an
    unassigned mailbox, the other unassigned ones). Other people's mailboxes are never touched."""
    owner = ConnectedEmailAccount.user_id == user_id if user_id is not None else ConnectedEmailAccount.user_id.is_(None)
    for other in db.scalars(select(ConnectedEmailAccount).where(ConnectedEmailAccount.org_id == org_id,
                                                                ConnectedEmailAccount.id != keep_id, owner,
                                                                ConnectedEmailAccount.status != "DISCONNECTED")):
        if other.provider == "gmail" and other.refresh_token_enc:
            try:
                from .client import revoke
                revoke(decrypt(other.refresh_token_enc))
            except Exception:
                pass
        other.refresh_token_enc = other.access_token_enc = None
        other.status = "DISCONNECTED"
        log_activity(db, org_id, "gmail_disconnected", "integration", str(other.id),
                     f"Mailbox replaced by a new connection: {other.email}")


def mark_revoked(db: Session, account, message: str) -> None:
    account.status = "REVOKED"
    account.last_error = message
    notify(db, account.org_id, "gmail_auth", "Gmail authorization problem", message, dedupe_key=f"gmail_auth:{account.id}")
    log_activity(db, account.org_id, "gmail_revoked", "integration", str(account.id), message)


def build_query(rules: dict, after: datetime | None) -> str:
    parts = []
    if after:
        parts.append(f"after:{int(after.timestamp())}")
    if rules.get("sender_filters"):
        parts.append("from:(" + " OR ".join(f'"{s}"' for s in rules["sender_filters"]) + ")")
    if rules.get("subject_filters"):
        parts.append("subject:(" + " OR ".join(f'"{s}"' for s in rules["subject_filters"]) + ")")
    return " ".join(parts)


def passes_filters(rules: dict, sender: str, subject: str, received: datetime) -> bool:
    sf = [s.lower() for s in rules.get("sender_filters", []) if s]
    if sf and not any(s in sender.lower() for s in sf):
        return False
    sj = [s.lower() for s in rules.get("subject_filters", []) if s]
    if sj and not any(s in subject.lower() for s in sj):
        return False
    start = rules.get("processing_start_date")
    if start:
        try:
            if received.date() < datetime.fromisoformat(start).date():
                return False
        except ValueError:
            pass
    floor = read_floor(rules)
    if floor and received is not None:
        r = received if received.tzinfo else received.replace(tzinfo=timezone.utc)
        if r < floor:
            return False
    return True


def _resume_floor(rules: dict) -> datetime | None:
    from ..pause import resume_floor
    return resume_floor(rules)


def sync_account(db: Session, account: ConnectedEmailAccount, client: GmailClient | None = None) -> dict:
    """Pull new messages matching filters; store them + attachments; enqueue processing. Idempotent."""
    if account.provider == "imap":
        from .imap_sync import sync_imap_account
        return sync_imap_account(db, account)
    stats = {"listed": 0, "new": 0, "skipped": 0}
    rules = get_rules(db, account.org_id)
    state = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == account.id))
    if state is None:
        state = GmailSyncState(org_id=account.org_id, account_id=account.id)
        db.add(state)
        db.flush()
    if not rules.get("gmail_monitoring_enabled", True) or (rules.get("processing") or {}).get("paused"):
        state.next_sync_at = utcnow() + timedelta(seconds=sync_frequency(account))
        return stats  # the read position is kept, so on resume the paused period can still be fetched
    if not can_read(account):  # signed in without ticking "read your email": say so instead of failing every minute
        account.status, account.last_error = "ERROR", NO_READ_PERMISSION
        state.next_sync_at = utcnow() + timedelta(hours=1)
        notify(db, account.org_id, "integration", f"{account.email}: mailbox not readable", NO_READ_PERMISSION,
               dedupe_key=f"gmail_scope:{account.id}")
        return stats
    client = client or client_for(db, account)
    after = None
    if rules.get("processing_start_date"):
        try:
            after = datetime.fromisoformat(rules["processing_start_date"]).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    if state.last_internal_date_ms:  # small overlap keeps frequent polls cheap; duplicates are rejected by the unique constraint
        resume = datetime.fromtimestamp(state.last_internal_date_ms / 1000, tz=timezone.utc) - RESCAN_OVERLAP
        after = max(after, resume) if after else resume
    rules = with_read_floor(account, rules, bool(state.last_internal_date_ms))
    if after is None:
        after = utcnow() - FIRST_READ_WINDOW
    floor = read_floor(rules)
    if floor and floor > after:  # resumed "from now" / from a chosen time: don't fetch what came before it
        after = floor
    labels = None
    try:
        if rules.get("label_filters"):
            by_name = {l["name"].lower(): l["id"] for l in client.list_labels()}
            by_id = set(by_name.values())
            labels = [by_name.get(x.lower(), x if x in by_id else None) for x in rules["label_filters"]]
            labels = [x for x in labels if x] or None
        q = build_query(rules, after)
        if labels:  # Gmail ANDs multiple labelIds, so query each label and union the results
            seen, listed = set(), []
            for lid in labels:
                for m in client.list_messages(q=q, label_ids=[lid]):
                    if m["id"] not in seen:
                        seen.add(m["id"])
                        listed.append(m)
        else:
            listed = client.list_messages(q=q)
    except GmailAuthRevoked as e:
        mark_revoked(db, account, str(e))
        raise
    except GmailRateLimited:
        state.next_sync_at = utcnow() + RATE_LIMIT_WAIT
        stats["rate_limited"] = True
        return stats
    stats["listed"] = len(listed)
    max_ms = state.last_internal_date_ms or 0
    fetched, partial = 0, False
    # oldest first (Gmail lists newest first): when a run stops early, everything before the read position is stored,
    # so the position can always move forward and the next run picks up the rest
    for ref in reversed(listed):
        mid = ref["id"]
        if db.scalar(select(GmailMessage.id).where(GmailMessage.org_id == account.org_id, GmailMessage.gmail_message_id == mid)):
            continue
        if fetched >= MAX_FETCH_PER_SYNC:  # the rest on the next run (soon); what is stored so far is kept
            partial = True
            break
        fetched += 1
        try:
            with db.begin_nested():
                parsed = parse_message(client.get_message(mid))
                _store_message(db, client, account, rules, mid, parsed, stats)
        except GmailRateLimited:  # Google's per-minute quota: keep what is stored, carry on in a minute
            partial = stats["rate_limited"] = True
            break
        max_ms = max(max_ms, parsed["internal_date_ms"])
    if max_ms:
        state.last_internal_date_ms = max_ms
    state.last_sync_at = utcnow()
    state.next_sync_at = utcnow() + timedelta(seconds=sync_frequency(account))
    if partial:  # more to fetch: soon, or in a minute after Google's per-minute quota
        state.next_sync_at = utcnow() + (RATE_LIMIT_WAIT if stats.get("rate_limited") else timedelta(seconds=MIN_SYNC_SECONDS))
        stats["more"] = True
    account.last_error = None
    if account.status in ("ERROR",):
        account.status = "CONNECTED"
    return stats


def _store_message(db, client, account, rules, mid, parsed, stats) -> None:
    """One downloaded message: filters, then the message, its attachments and its processing job."""
    if not passes_filters(rules, parsed["sender"], parsed["subject"], parsed["received_at"]):
        stats["skipped"] += 1
        return
    from ..documents import choose_body
    body = choose_body(parsed["text_plain"], parsed["text_html"])
    msg = GmailMessage(org_id=account.org_id, account_id=account.id, gmail_message_id=mid,
                       gmail_thread_id=parsed["thread_id"] or mid, sender=parsed["sender"][:500],
                       subject=parsed["subject"], received_at=parsed["received_at"], label_ids=parsed["label_ids"],
                       body_text=body, status="RECEIVED")
    try:
        with db.begin_nested():
            db.add(msg)
            db.flush()
    except IntegrityError:
        return  # concurrent worker already stored it
    for a in parsed["attachments"]:
        _store_attachment(db, client, account, msg, mid, a)
    enqueue(db, "process_message", {"message_id": str(msg.id)}, org_id=account.org_id, dedupe_key=f"msg:{msg.id}")
    stats["new"] += 1


def _store_attachment(db, client, account, msg, mid, a) -> None:
    filename = effective_filename(a["filename"], a["mime_type"])
    ext = Path(filename.lower()).suffix
    row = GmailAttachment(org_id=account.org_id, message_id=msg.id, gmail_attachment_id=a.get("attachment_id"),
                          filename=filename[:500], mime_type=a["mime_type"], size_bytes=a.get("size") or 0)
    db.add(row)
    max_bytes = get_settings().max_attachment_bytes
    if ext not in SUPPORTED_EXT:
        row.extraction_status = "SKIPPED"
        row.extraction_error = f"unsupported type {ext or '(none)'}"
        return
    if row.size_bytes > max_bytes:
        row.extraction_status = "SKIPPED"
        row.extraction_error = "attachment too large"
        return
    try:
        if a.get("data") is not None:  # IMAP: bytes already downloaded with the message
            data = a["data"]
        elif a.get("attachment_id"):
            data = client.get_attachment(mid, a["attachment_id"])
        else:
            from .client import _b64
            data = _b64(a["inline_data"])
        if len(data) > max_bytes:
            row.extraction_status, row.extraction_error = "SKIPPED", "attachment too large"
            return
        row.size_bytes = len(data)
        row.sha256 = sha256(data)
        row.storage_key = make_storage_key(account.org_id, msg.id, filename)
        get_storage().put(row.storage_key, data)
    except (GmailAuthRevoked, GmailRateLimited):
        raise  # rate limit: the whole message is fetched again on the next run
    except Exception as e:
        row.extraction_status, row.extraction_error = "FAILED", f"download failed: {e}"[:500]
    db.flush()


def schedule_due_syncs(db: Session) -> int:
    """Called by the worker scheduler: queue a sync for every connected account that is due (polling fallback)."""
    n = 0
    now = utcnow()
    rows = db.execute(select(ConnectedEmailAccount, GmailSyncState).join(
        GmailSyncState, GmailSyncState.account_id == ConnectedEmailAccount.id, isouter=True)
        .where(ConnectedEmailAccount.status.in_(["CONNECTED", "ERROR"]))).all()
    for acct, st in rows:
        if st is None or st.next_sync_at is None or st.next_sync_at <= now:
            if enqueue(db, "sync_account", {"account_id": str(acct.id)}, org_id=acct.org_id, dedupe_key=f"sync:{acct.id}"):
                n += 1
    return n


def ensure_watch(db: Session, account, client: GmailClient | None = None) -> None:
    """Optional Pub/Sub push: register users.watch when a topic is configured. Polling remains the fallback."""
    topic = get_settings().gmail_pubsub_topic
    if not topic or account.provider != "gmail":
        return
    if account.watch_expiration and account.watch_expiration - utcnow() > timedelta(days=1):
        return
    client = client or client_for(db, account)
    try:
        res = client.watch(topic)
        account.watch_expiration = datetime.fromtimestamp(int(res["expiration"]) / 1000, tz=timezone.utc)
    except Exception as e:  # watch failure must not break polling
        log.warning("gmail watch failed: %s", e)
