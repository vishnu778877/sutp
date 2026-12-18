"""IMAP (app password) mode: parsing, sync idempotency/watermark/filters, auth failure, API + secret handling.
No real mailbox is contacted: imaplib is replaced by an in-memory fake."""
import imaplib
from email.message import EmailMessage
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api import deps, integrations
from app.db import session_scope
from app.main import app
from app.models import ConnectedEmailAccount, GmailAttachment, GmailMessage
from app.security import decrypt
from app.services.gmail import imap_sync
from app.services.gmail.imap_client import ImapAuthError, ImapMailbox, parse_rfc822
from app.services.rules import save_rules
from .helpers import *  # noqa

client = TestClient(app)
PASSWORD = "abcdefghijklmnop"


def make_mail(subject="Load REF1", sender="shipper@cust.example.com", mid="<a1@cust.example.com>", body="Dallas, TX to Atlanta, GA",
              attach=True, references=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = sender, "ops@acme.example.com", subject, mid
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    m["Date"] = format_datetime(datetime.now(timezone.utc) - timedelta(minutes=10))  # recent: inside the first-read window
    if references:
        m["References"] = references
    m.set_content(body)
    if attach:
        m.add_attachment(b"origin,dest\nDallas,Atlanta\n", maintype="text", subtype="csv", filename="load.csv")
    return m.as_bytes()


class FakeConn:
    """Subset of imaplib.IMAP4_SSL that ImapMailbox uses."""
    full_fetches = 0

    def __init__(self, folders, password_ok=True):
        self.folders, self.password_ok = folders, password_ok  # {name: {uid: raw}}
        self.current, self.readonly = None, None

    def login(self, user, pw):
        if not self.password_ok:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"ok"]

    def logout(self):
        return "BYE", []

    def list(self):
        return "OK", [f'(\\HasNoChildren) "/" "{n}"'.encode() for n in self.folders] + [b'(\\Noselect) "/" "[Gmail]"']

    def select(self, folder, readonly=False):
        name = folder.strip('"')
        if name not in self.folders:
            return "NO", [b"nope"]
        self.current, self.readonly = name, readonly
        return "OK", [b"1"]

    def response(self, code):
        return code, [b"777"]

    def uid(self, cmd, *args):
        msgs = self.folders[self.current]
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u in sorted(msgs))]
        uid, what = int(args[0]), args[1]
        raw = msgs.get(uid)
        if raw is None:
            return "NO", []
        if "HEADER.FIELDS" in what:
            import email
            m = email.message_from_bytes(raw)
            raw = "".join(f"{k}: {m[k]}\r\n" for k in ("From", "Subject", "Date", "Message-ID") if m[k]).encode() + b"\r\n"
        else:
            FakeConn.full_fetches += 1
        return "OK", [(f"{uid} (UID {uid})".encode(), raw), b")"]


def mailbox_for(folders, ok=True):
    return ImapMailbox("ops@acme.example.com", PASSWORD, conn_factory=lambda: FakeConn(folders, ok))


def test_parse_rfc822_body_attachment_and_stable_ids():
    p = parse_rfc822(make_mail(), "INBOX", "INBOX:1:1")
    assert "Dallas" in p["text_plain"] and p["sender"].startswith("shipper@")
    assert [a["filename"] for a in p["attachments"]] == ["load.csv"] and p["attachments"][0]["data"].startswith(b"origin")
    assert len(p["id"]) == 64 and p["label_ids"] == ["INBOX"]
    # same Message-ID in another folder -> same id (Gmail shows one mail under many labels)
    assert parse_rfc822(make_mail(), "Loads", "Loads:9:4")["id"] == p["id"]
    # replies share a thread id with the original
    reply = parse_rfc822(make_mail(mid="<b2@x>", references="<a1@cust.example.com>"), "INBOX", "x")
    assert reply["thread_id"] == parse_rfc822(make_mail(mid="<a1@cust.example.com>"), "INBOX", "y")["thread_id"]


def test_sync_stores_once_uses_uid_watermark_and_read_only(org):
    folders = {"INBOX": {1: make_mail(), 2: make_mail(subject="Load REF2", mid="<a2@cust.example.com>", attach=False)}}
    with session_scope() as db:
        acct = db.get(ConnectedEmailAccount, org["account_id"])
        acct.provider = "imap"
        s1 = imap_sync.sync_imap_account(db, acct, mailbox=mailbox_for(folders))
    assert s1["new"] == 2
    with session_scope() as db:
        assert db.scalar(select(GmailMessage.id).limit(1)) is not None
        att = db.scalars(select(GmailAttachment)).all()
        assert len(att) == 1 and att[0].storage_key and att[0].sha256
        assert db.get(ConnectedEmailAccount, org["account_id"]).config["imap_state"]["INBOX"] == {"v": 777, "u": 2}
    FakeConn.full_fetches = 0
    with session_scope() as db:  # nothing new: no message is downloaded again
        s2 = imap_sync.sync_imap_account(db, db.get(ConnectedEmailAccount, org["account_id"]), mailbox=mailbox_for(folders))
    assert s2["new"] == 0 and FakeConn.full_fetches == 0
    folders["INBOX"][3] = make_mail(subject="Load REF3", mid="<a3@cust.example.com>", attach=False)
    with session_scope() as db:
        s3 = imap_sync.sync_imap_account(db, db.get(ConnectedEmailAccount, org["account_id"]), mailbox=mailbox_for(folders))
    assert s3["new"] == 1 and FakeConn.full_fetches == 1
    with session_scope() as db:
        assert len(db.scalars(select(GmailMessage)).all()) == 3


def test_sync_respects_sender_filter_and_dedupes_across_folders(org):
    folders = {"INBOX": {1: make_mail(), 2: make_mail(sender="spam@other.example.com", mid="<s@o>")},
               "Loads": {1: make_mail()}}  # same Message-ID as INBOX/1
    with session_scope() as db:
        acct = db.get(ConnectedEmailAccount, org["account_id"])
        acct.provider = "imap"
        save_rules(db, org["org_id"], {"sender_filters": ["cust.example.com"], "label_filters": ["INBOX", "Loads"]})
        st = imap_sync.sync_imap_account(db, acct, mailbox=mailbox_for(folders))
    assert st["new"] == 1 and st["skipped"] == 1
    with session_scope() as db:
        assert len(db.scalars(select(GmailMessage)).all()) == 1


def test_sync_auth_failure_marks_account_revoked(org):
    with session_scope() as db:
        acct = db.get(ConnectedEmailAccount, org["account_id"])
        acct.provider = "imap"
        with pytest.raises(ImapAuthError):
            imap_sync.sync_imap_account(db, acct, mailbox=mailbox_for({"INBOX": {}}, ok=False))
        assert acct.status == "REVOKED" and PASSWORD not in (acct.last_error or "")


# ---------------- API
@pytest.fixture(autouse=True)
def _reset_limits():
    deps._hits.clear()


def register(email="a@acme.example.com"):
    r = client.post("/api/auth/register", json={"email": email, "password": "correct-horse-battery", "full_name": "A", "organization_name": "Acme"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class _OkMailbox:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False


class _BadMailbox(_OkMailbox):
    def __enter__(self):
        raise ImapAuthError("Could not sign in to Gmail over IMAP.")


def test_connect_imap_api_encrypts_password_and_never_returns_it(monkeypatch):
    h = register()
    monkeypatch.setattr(integrations, "ImapMailbox", _OkMailbox)
    r = client.post("/api/gmail/connect-imap", headers=h, json={"email": "Broker@Acme.Example.com", "app_password": "abcd efgh ijkl mnop"})
    assert r.status_code == 200 and "abcd" not in r.text and r.json()["auth_type"] == "imap"
    st = client.get("/api/gmail/status", headers=h)
    assert st.json()["auth_type"] == "imap" and st.json()["connected"] and PASSWORD not in st.text
    with session_scope() as db:
        a = db.scalars(select(ConnectedEmailAccount)).one()
        assert a.provider == "imap" and a.email == "broker@acme.example.com"
        assert PASSWORD not in a.refresh_token_enc and decrypt(a.refresh_token_enc) == PASSWORD  # spaces stripped, stored encrypted


def test_connect_imap_rejects_bad_login_without_storing(monkeypatch):
    h = register()
    monkeypatch.setattr(integrations, "ImapMailbox", _BadMailbox)
    r = client.post("/api/gmail/connect-imap", headers=h, json={"email": "b@acme.example.com", "app_password": "wrongwrongwrong"})
    assert r.status_code == 400 and "wrongwrong" not in r.text
    assert client.get("/api/gmail/status", headers=h).json()["status"] == "DISCONNECTED"
    assert client.post("/api/gmail/connect-imap", headers=h, json={"email": "not-an-email", "app_password": "abcdefghijkl"}).status_code == 422


def test_each_person_connects_their_own_mailbox_and_a_new_one_replaces_only_their_own(monkeypatch):
    h = register()
    monkeypatch.setattr(integrations, "ImapMailbox", _OkMailbox)
    client.post("/api/users", headers=h, json={"email": "m@acme.example.com", "password": "correct-horse-battery", "role": "member"})
    mh = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "m@acme.example.com", "password": "correct-horse-battery"}).json()["access_token"]}
    assert client.post("/api/gmail/connect-imap", headers=mh, json={"email": "b@acme.example.com", "app_password": "abcdefghijkl"}).status_code == 200
    assert client.post("/api/gmail/connect-imap", headers=h, json={"email": "one@acme.example.com", "app_password": "abcdefghijkl"}).status_code == 200
    assert client.post("/api/gmail/connect-imap", headers=h, json={"email": "two@acme.example.com", "app_password": "abcdefghijkl"}).status_code == 200
    assert client.get("/api/gmail/status", headers=h).json()["account_email"] == "two@acme.example.com"
    with session_scope() as db:
        rows = {a.email: a for a in db.scalars(select(ConnectedEmailAccount))}
        assert rows["one@acme.example.com"].status == "DISCONNECTED" and rows["one@acme.example.com"].refresh_token_enc is None
        assert rows["two@acme.example.com"].status == "CONNECTED"
        assert rows["b@acme.example.com"].status == "CONNECTED"  # the other person's mailbox is untouched
    assert client.get("/api/gmail/status", headers=mh).json()["account_email"] == "b@acme.example.com"
    assert client.post("/api/gmail/disconnect", headers=h).status_code == 200  # no Google revoke call for IMAP accounts


# ---------------- Google OAuth client entered in the UI
CID = "123456789-abcdefg.apps.googleusercontent.com"


def test_oauth_config_ui_roundtrip_is_admin_only_and_secret_never_returned(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "google_client_id", "")
    monkeypatch.setattr(s, "google_client_secret", "")
    h = register()
    assert client.post("/api/gmail/connect", headers=h).status_code == 503  # nothing configured yet
    assert client.get("/api/gmail/oauth-config", headers=h).json()["configured"] is False
    client.post("/api/users", headers=h, json={"email": "m@acme.example.com", "password": "correct-horse-battery", "role": "member"})
    mh = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "m@acme.example.com", "password": "correct-horse-battery"}).json()["access_token"]}
    assert client.put("/api/gmail/oauth-config", headers=mh, json={"client_id": CID, "client_secret": "GOCSPX-supersecretvalue"}).status_code == 403
    assert client.put("/api/gmail/oauth-config", headers=h, json={"client_id": "bad-id", "client_secret": "GOCSPX-supersecretvalue"}).status_code == 422
    assert client.put("/api/gmail/oauth-config", headers=h, json={"client_id": CID}).status_code == 422  # secret required first time
    r = client.put("/api/gmail/oauth-config", headers=h, json={"client_id": CID, "client_secret": "GOCSPX-supersecretvalue"})
    assert r.status_code == 200 and "supersecret" not in r.text
    d = r.json()
    assert d["configured"] and d["source"] == "ui" and d["client_id"] == CID and d["redirect_uri"].endswith("/api/gmail/oauth/callback")
    assert "supersecret" not in client.get("/api/gmail/oauth-config", headers=h).text
    assert client.get("/api/gmail/status", headers=h).json()["oauth_configured"] is True
    url = client.post("/api/gmail/connect", headers=h).json()["authorization_url"]
    assert "client_id=123456789-abcdefg" in url and "supersecret" not in url
    from app.models import GoogleOAuthSetting
    with session_scope() as db:
        row = db.scalars(select(GoogleOAuthSetting)).one()
        assert "supersecret" not in row.client_secret_enc and decrypt(row.client_secret_enc) == "GOCSPX-supersecretvalue"
    # editing without a new secret keeps the stored one; custom redirect accepted, invalid rejected
    assert client.put("/api/gmail/oauth-config", headers=h, json={"client_id": CID, "redirect_uri": "javascript:alert(1)"}).status_code == 422
    r = client.put("/api/gmail/oauth-config", headers=h, json={"client_id": CID, "redirect_uri": "https://app.example.com/api/gmail/oauth/callback"})
    assert r.status_code == 200 and r.json()["redirect_uri"].startswith("https://app.example.com")
    with session_scope() as db:
        assert decrypt(db.scalars(select(GoogleOAuthSetting)).one().client_secret_enc) == "GOCSPX-supersecretvalue"
    assert client.delete("/api/gmail/oauth-config", headers=h).json()["configured"] is False


def test_oauth_exchange_and_refresh_use_the_org_client(monkeypatch):
    import httpx
    from app.services.gmail import client as gc
    from app.services.gmail.oauth_config import OAuthCreds
    creds = OAuthCreds(CID, "S3CRET-FROM-UI", "https://x.example.com/cb", "ui")
    seen = []

    def handler(request):
        seen.append(dict(x.split("=", 1) for x in request.content.decode().split("&")))
        return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "expires_in": 3600})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    gc.exchange_code("code1", http=http, creds=creds)

    class Store:
        refresh_token, access_token, expires_at = "r", None, None
        def update(self, *a): pass
    Store.creds = creds
    gc.GmailClient(Store(), http=http)._access_token()
    assert all(p["client_id"].startswith("123456789-abcdefg") and p["client_secret"] == "S3CRET-FROM-UI" for p in seen) and len(seen) == 2


def test_changing_oauth_client_flags_connected_google_account_for_reconnect(monkeypatch):
    h = register()
    from app.models import ConnectedEmailAccount as A
    client.put("/api/gmail/oauth-config", headers=h, json={"client_id": CID, "client_secret": "GOCSPX-supersecretvalue"})
    with session_scope() as db:
        from app.models import Organization
        org_id = db.scalars(select(Organization)).one().id
        db.add(A(org_id=org_id, email="g@acme.example.com", provider="gmail", refresh_token_enc="x", status="CONNECTED"))
    r = client.put("/api/gmail/oauth-config", headers=h, json={"client_id": "999-other.apps.googleusercontent.com", "client_secret": "GOCSPX-anotherone123"})
    assert r.json()["reconnect_required"] is True
    assert client.get("/api/gmail/status", headers=h).json()["status"] == "REVOKED"
