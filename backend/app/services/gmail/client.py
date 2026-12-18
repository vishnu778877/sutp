"""Gmail via the official REST API (httpx), Google OAuth 2.0 web-server flow.
Scope: gmail.readonly only (we never modify the mailbox). Passwords are never requested or stored."""
import base64
import email.utils
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import httpx
from ...config import get_settings

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "openid", "email"]


class GmailAuthRevoked(Exception):
    """Refresh token invalid/revoked -> account must be reconnected."""


class GmailApiError(Exception):
    pass


class GmailRateLimited(GmailApiError):
    """Google's per-mailbox quota ("Units per minute per user"): wait a minute and carry on, nothing is wrong."""


def _creds(creds):
    """Explicit per-organization credentials (UI), else the server's env settings."""
    if creds is not None:
        return creds.client_id, creds.client_secret, creds.redirect_uri
    s = get_settings()
    return s.google_client_id, s.google_client_secret, s.google_redirect_uri


def authorization_url(state: str, creds=None, scopes: list[str] | None = None) -> str:
    cid, _secret, redirect = _creds(creds)
    q = {"client_id": cid, "redirect_uri": redirect, "response_type": "code",
         "scope": " ".join(scopes or SCOPES), "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true",
         "state": state}
    return f"{AUTH_URL}?{urlencode(q)}"


def exchange_code(code: str, http: httpx.Client | None = None, creds=None) -> dict:
    cid, secret, redirect = _creds(creds)
    http = http or httpx.Client(timeout=30)
    r = http.post(TOKEN_URL, data={"code": code, "client_id": cid, "client_secret": secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"})
    if r.status_code != 200:
        raise GmailApiError(f"token exchange failed: {r.status_code} {r.text[:200]}")
    return r.json()


def revoke(token: str, http: httpx.Client | None = None) -> None:
    try:
        (http or httpx.Client(timeout=15)).post(REVOKE_URL, data={"token": token})
    except httpx.HTTPError:
        log.warning("token revoke call failed")


def id_token_claims(id_token: str) -> dict:
    """The id_token comes straight from Google's token endpoint over TLS, so the payload can be read without re-verifying."""
    import json
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


def email_from_id_token(id_token: str) -> str | None:
    return id_token_claims(id_token).get("email")


class GmailClient:
    """Wraps one connected account. `token_store` supplies/persists tokens (see gmail/service.py)."""

    def __init__(self, token_store, http: httpx.Client | None = None):
        self.store = token_store
        self.http = http or httpx.Client(timeout=60)

    def _access_token(self, force=False) -> str:
        st = self.store
        if (not force and st.access_token and st.expires_at
                and st.expires_at - datetime.now(timezone.utc) > timedelta(seconds=60)):
            return st.access_token
        cid, secret, _redirect = _creds(getattr(st, "creds", None))
        r = self.http.post(TOKEN_URL, data={"client_id": cid, "client_secret": secret,
                                            "refresh_token": st.refresh_token, "grant_type": "refresh_token"})
        if r.status_code == 400 and "invalid_grant" in r.text:
            raise GmailAuthRevoked("Google authorization was revoked or expired; reconnect Gmail.")
        if r.status_code != 200:
            raise GmailApiError(f"token refresh failed: {r.status_code}")
        d = r.json()
        st.update(d["access_token"], datetime.now(timezone.utc) + timedelta(seconds=int(d.get("expires_in", 3600))))
        return d["access_token"]

    def _get(self, path: str, params=None) -> dict:
        for attempt in range(2):
            tok = self._access_token(force=attempt == 1)
            r = self.http.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {tok}"})
            if r.status_code == 401 and attempt == 0:
                continue
            low = r.text.lower()
            if r.status_code == 429 or (r.status_code == 403 and ("ratelimitexceeded" in low or "quota exceeded" in low)):
                raise GmailRateLimited(f"Gmail rate limit {r.status_code}")
            if r.status_code in (401, 403) and "insufficient" not in low and "quota" not in low and attempt == 1:
                raise GmailAuthRevoked("Gmail rejected the credentials; reconnect Gmail.")
            if r.status_code == 429 or r.status_code >= 500:
                raise GmailApiError(f"Gmail API temporary error {r.status_code}")
            if r.status_code >= 400:
                raise GmailApiError(f"Gmail API error {r.status_code}: {r.text[:200]}")
            return r.json()
        raise GmailApiError("Gmail request failed")

    def profile(self) -> dict:
        return self._get("/profile")

    def list_labels(self) -> list[dict]:
        return self._get("/labels").get("labels", [])

    def list_messages(self, q: str = "", label_ids: list[str] | None = None, max_pages: int = 50) -> list[dict]:
        """Gmail returns newest first, so a cap on pages would silently drop the OLDEST new mail after downtime (the sync
        cursor still moves to the newest message). 50 pages = 5,000 messages per poll; beyond that is logged loudly."""
        out, token = [], None
        for _ in range(max_pages):
            params = {"maxResults": 100}
            if q:
                params["q"] = q
            if label_ids:
                params["labelIds"] = label_ids
            if token:
                params["pageToken"] = token
            d = self._get("/messages", params)
            out += d.get("messages", [])
            token = d.get("nextPageToken")
            if not token:
                break
        else:
            log.error("Gmail listing hit the %d-page cap with more results available; older new mail may be skipped", max_pages)
        return out

    def get_message(self, mid: str) -> dict:
        return self._get(f"/messages/{mid}", {"format": "full"})

    def get_thread(self, tid: str) -> dict:
        return self._get(f"/threads/{tid}", {"format": "metadata"})

    def get_attachment(self, mid: str, aid: str) -> bytes:
        d = self._get(f"/messages/{mid}/attachments/{aid}")
        return _b64(d.get("data", ""))

    def watch(self, topic: str, label_ids: list[str] | None = None) -> dict:
        tok = self._access_token()
        body = {"topicName": topic, "labelIds": label_ids or ["INBOX"], "labelFilterBehavior": "INCLUDE"}
        r = self.http.post(f"{API}/watch", json=body, headers={"Authorization": f"Bearer {tok}"})
        if r.status_code != 200:
            raise GmailApiError(f"watch failed: {r.status_code} {r.text[:200]}")
        return r.json()


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def parse_message(msg: dict) -> dict:
    """Gmail `full` message -> {sender, subject, received_at, label_ids, text_plain, text_html, attachments[]}."""
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    plain, html, atts = [], [], []

    def walk(part):
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        fn = part.get("filename") or ""
        if not fn and mime.startswith("image/") and body.get("attachmentId"):
            fn = f"inline-image-{len(atts) + 1}.{mime.split('/', 1)[1]}"  # pasted screenshot without a name
        if fn and (body.get("attachmentId") or body.get("data")):
            atts.append({"filename": fn, "mime_type": mime, "size": body.get("size", 0),
                         "attachment_id": body.get("attachmentId"), "inline_data": body.get("data")})
        elif mime == "text/plain" and body.get("data"):
            plain.append(_b64(body["data"]).decode(_charset(part), errors="replace"))
        elif mime == "text/html" and body.get("data"):
            html.append(_b64(body["data"]).decode(_charset(part), errors="replace"))
        for p in part.get("parts", []) or []:
            walk(p)

    walk(msg.get("payload", {}))
    try:
        received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc)
    except (KeyError, ValueError):
        received = email.utils.parsedate_to_datetime(headers["date"]) if "date" in headers else datetime.now(timezone.utc)
    return {"sender": headers.get("from", ""), "subject": headers.get("subject", ""), "received_at": received,
            "label_ids": msg.get("labelIds", []), "text_plain": "\n".join(plain), "text_html": "\n".join(html),
            "attachments": atts, "thread_id": msg.get("threadId"), "id": msg.get("id"),
            "internal_date_ms": int(msg.get("internalDate", 0))}


def _charset(part) -> str:
    for h in part.get("headers", []):
        if h["name"].lower() == "content-type" and "charset=" in h["value"].lower():
            return h["value"].lower().split("charset=")[1].split(";")[0].strip('" ')
    return "utf-8"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
