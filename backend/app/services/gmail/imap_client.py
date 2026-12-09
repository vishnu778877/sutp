"""Read-only Gmail access over IMAP using a Google *app password* (alternative to the OAuth sign-in).

Safety properties:
 * the server host is fixed (imap.gmail.com:993, TLS with certificate verification); it is not user-configurable
 * folders are opened with EXAMINE (readonly) and messages are fetched with BODY.PEEK, so nothing is flagged, moved or deleted
 * the password is only ever held in memory for the duration of a connection; it is stored Fernet-encrypted by the caller
 * errors never contain the password
"""
import email
import email.utils
import hashlib
import imaplib
import logging
import re
import socket
import ssl
from datetime import datetime, timezone
from email import policy
from .client import GmailApiError, GmailAuthRevoked

log = logging.getLogger(__name__)

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
TIMEOUT = 30
AUTH_HELP = ("Could not sign in to Gmail over IMAP. Check that IMAP is enabled for the mailbox, 2-Step Verification is on, "
             "and that you entered a Google app password (not the normal account password).")


class ImapAuthError(GmailAuthRevoked):
    """Login refused (wrong/revoked app password, IMAP disabled) -> account must be reconnected."""


class ImapError(GmailApiError):
    """Network/protocol problem; the next poll retries."""


def _clean(s: str, what: str) -> str:
    if not s or any(ord(c) < 32 for c in s):
        raise ImapError(f"invalid {what}")
    return s


def quote_folder(name: str) -> str:
    _clean(name, "folder name")
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def normalize_app_password(pw: str) -> str:
    return re.sub(r"\s+", "", pw or "")  # Google displays app passwords in 4 groups separated by spaces


class ImapMailbox:
    """Thin wrapper over imaplib. `conn_factory` is injectable for tests."""

    def __init__(self, address: str, password: str, conn_factory=None):
        self.address, self._password = address, password
        self._factory = conn_factory or self._default_factory
        self.conn = None

    @staticmethod
    def _default_factory():
        return imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self):
        try:
            self.conn = self._factory()
            self.conn.login(_clean(self.address, "address"), self._password)
        except imaplib.IMAP4.error as e:
            self.close()
            log.info("imap login refused for %s", self.address)
            raise ImapAuthError(AUTH_HELP) from None
        except UnicodeEncodeError:
            self.close()
            raise ImapAuthError(AUTH_HELP) from None
        except (OSError, socket.timeout, ssl.SSLError) as e:
            self.close()
            raise ImapError(f"could not reach the Gmail IMAP server: {type(e).__name__}") from None

    def close(self):
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass
            self.conn = None

    # ---- folders
    def list_folders(self) -> list[str]:
        typ, data = self.conn.list()
        if typ != "OK":
            raise ImapError("could not list folders")
        out = []
        for raw in data or []:
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
            if not m or "\\noselect" in m.group("flags").lower():
                continue
            name = m.group("name").strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            out.append(name)
        return out

    def select(self, folder: str) -> int:
        """Open read-only; returns UIDVALIDITY."""
        typ, _ = self.conn.select(quote_folder(folder), readonly=True)
        if typ != "OK":
            raise ImapError(f"folder not found: {folder}")
        _typ, val = self.conn.response("UIDVALIDITY")
        try:
            return int(val[0])
        except (TypeError, ValueError, IndexError):
            return 0

    # ---- messages
    def search_uids(self, since: datetime | None) -> list[int]:
        crit = ["ALL"] if since is None else ["SINCE", since.strftime("%d-%b-%Y")]
        typ, data = self.conn.uid("SEARCH", None, *crit)
        if typ != "OK":
            raise ImapError("search failed")
        return sorted(int(x) for x in (data[0] or b"").split())

    def _fetch(self, uid: int, what: str) -> bytes | None:
        typ, data = self.conn.uid("FETCH", str(uid), what)
        if typ != "OK":
            return None
        for item in data or []:
            if isinstance(item, tuple) and len(item) >= 2:
                return item[1]
        return None

    def fetch_headers(self, uid: int) -> dict | None:
        raw = self._fetch(uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
        if raw is None:
            return None
        m = email.message_from_bytes(raw, policy=policy.default)
        return {"sender": str(m.get("From", "")), "subject": str(m.get("Subject", "")), "date": str(m.get("Date", "")),
                "message_id": str(m.get("Message-ID", "")).strip()}

    def fetch_message(self, uid: int) -> bytes | None:
        return self._fetch(uid, "(BODY.PEEK[])")


def _received(date_header: str) -> datetime:
    try:
        d = email.utils.parsedate_to_datetime(date_header)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()


def stable_ids(msg_id_header: str, references: str, in_reply_to: str, fallback: str) -> tuple[str, str]:
    """(message_id, thread_id): both 64-hex, stable across folders (Gmail shows one mail under many labels)."""
    mid = _h(msg_id_header) if msg_id_header else _h(fallback)
    ref = (references.split() or [""])[0] if references else ""
    root = ref or in_reply_to.strip() or msg_id_header
    return mid, (_h(root) if root else mid)


def _collect_attachments(part, atts: list, top: bool = False) -> None:
    """Every attachment in the MIME tree, not only the top level: inline images inside multipart/related (pasted
    screenshots) and forwarded emails (message/rfc822, kept whole as one .eml) included. The body text parts are skipped."""
    ctype = part.get_content_type()
    if ctype == "message/rfc822" and not top:
        try:
            from ..documents import rfc822_bytes
            data = rfc822_bytes(part)
        except Exception:
            return
        name = part.get_filename() or f"forwarded-message-{len(atts) + 1}.eml"
        atts.append({"filename": name, "mime_type": ctype, "size": len(data), "attachment_id": None, "data": data})
        return
    if part.is_multipart():
        for p in part.iter_parts():
            _collect_attachments(p, atts)
        return
    if top:
        return  # a single-part message is just its body
    fn = part.get_filename()
    disposition = part.get_content_disposition()
    if not fn:
        if part.get_content_maintype() == "image":
            fn = f"inline-image-{len(atts) + 1}.{part.get_content_subtype()}"
        elif disposition == "attachment":
            fn = f"attachment-{len(atts) + 1}"
        else:
            return  # body text / html
    data = part.get_payload(decode=True)
    if data is None:
        return
    atts.append({"filename": fn, "mime_type": ctype, "size": len(data), "attachment_id": None, "data": data})


def parse_rfc822(raw: bytes, folder: str, fallback_id: str) -> dict:
    """Raw message -> same shape as gmail.client.parse_message (+ attachments carry `data`)."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    received = _received(str(msg.get("Date", "")))

    def body(kind):
        try:
            part = msg.get_body(preferencelist=(kind,))
            return part.get_content() if part is not None else ""
        except Exception:
            return ""

    atts = []
    try:
        _collect_attachments(msg, atts, top=True)
    except Exception as e:  # malformed MIME must not lose the message body
        log.warning("attachment parse failed: %s", type(e).__name__)
    mid, tid = stable_ids(str(msg.get("Message-ID", "")).strip(), str(msg.get("References", "")),
                          str(msg.get("In-Reply-To", "")), fallback_id)
    return {"id": mid, "thread_id": tid, "sender": str(msg.get("From", "")), "subject": str(msg.get("Subject", "")),
            "received_at": received, "label_ids": [folder], "text_plain": body("plain"), "text_html": body("html"),
            "attachments": atts, "internal_date_ms": int(received.timestamp() * 1000)}
