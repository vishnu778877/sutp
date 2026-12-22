"""Gmail, Truckstop, LLM-provider and rules endpoints."""
import logging
import secrets
from urllib.parse import quote
import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..config import get_settings
from ..db import get_db
from ..models import (ConnectedEmailAccount, GmailSyncState, GoogleOAuthSetting, LLMConfiguration, TruckstopApiRequest, TruckstopIntegration)
from ..security import encrypt, mask, read_state, signed_state
from ..services import jobs
from ..services.activity import log_activity
from ..services.gmail import client as gclient
from ..services.gmail import service as gmail
from ..services.gmail.imap_client import ImapAuthError, ImapError, ImapMailbox, normalize_app_password
from ..services.gmail.imap_sync import open_mailbox
from ..services.gmail.oauth_config import env_creds, get_creds, suggested_redirect_uri
from ..services.google_login import BIND_COOKIE, LoginError, complete_login
from ..services.llm.providers import LLMClient, LLMError, PROVIDERS
from ..services.rules import get_rules, save_rules
from ..services.truckstop import service as ts
from ..services.truckstop.mapping import merged_mapping
from ..services.truckstop.reference import COMMODITIES, EQUIPMENT_OPTIONS, EQUIPMENT_TYPES
from ..security import decrypt
from .deps import Ctx, admin_ctx, current_ctx, member_ctx, owner_ctx

log = logging.getLogger(__name__)

router = APIRouter()


# ===================================================== Gmail
def _gmail_config(db, org_id, acct):
    r = get_rules(db, org_id)
    return {"sync_frequency_seconds": gmail.sync_frequency(acct) if acct else gmail.DEFAULT_SYNC_SECONDS,
            "labels": r["label_filters"], "sender_filters": r["sender_filters"], "subject_filters": r["subject_filters"],
            "processing_start_date": r["processing_start_date"]}


@router.get("/gmail/status", tags=["gmail"])
def gmail_status(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    st = db.scalar(select(GmailSyncState).where(GmailSyncState.account_id == acct.id)) if acct else None
    return {"connected": bool(acct and acct.status == "CONNECTED"), "status": acct.status if acct else "DISCONNECTED",
            "account_email": acct.email if acct else None, "auth_type": ("imap" if acct.provider == "imap" else "oauth") if acct else None,
            "oauth_configured": get_creds(db, ctx.org_id) is not None,
            "last_sync_at": st.last_sync_at if st else None,
            "last_error": acct.last_error if acct else None, "config": _gmail_config(db, ctx.org_id, acct)}


CONNECT_BIND_COOKIE = "g_connect_bind"


@router.post("/gmail/connect", tags=["gmail"])
def gmail_connect(response: Response, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    creds = get_creds(db, ctx.org_id)
    if creds is None:
        raise HTTPException(503, "Google sign-in is not set up yet. Add the Google OAuth client ID and secret in Email Integration, or connect with an IMAP app password instead.")
    # The state is also bound to this browser by a cookie, so a link crafted by someone else cannot attach a victim's mailbox to
    # another organization (the callback only accepts a state whose bind value matches the cookie).
    bind = secrets.token_urlsafe(24)
    state = signed_state({"org": str(ctx.org_id), "user": str(ctx.user.id), "bind": bind})
    response.set_cookie(CONNECT_BIND_COOKIE, bind, max_age=600, path="/api", httponly=True, samesite="lax",
                        secure=get_settings().frontend_url.startswith("https://"))
    return {"authorization_url": gclient.authorization_url(state, creds)}


# ---- Google OAuth client (entered in the UI; falls back to the server's env vars)
class OAuthConfigIn(BaseModel):
    client_id: str = Field(min_length=10, max_length=300)
    client_secret: str | None = Field(default=None, max_length=200, repr=False)  # omit to keep the stored secret
    redirect_uri: str | None = Field(default=None, max_length=500)


def _oauth_config_out(db, org_id):
    row = db.scalar(select(GoogleOAuthSetting).where(GoogleOAuthSetting.org_id == org_id))
    creds = get_creds(db, org_id)
    return {"configured": creds is not None, "source": creds.source if creds else None,
            "client_id": creds.client_id if creds else None,
            "client_secret_masked": mask(creds.client_secret) if creds else None,
            "redirect_uri": creds.redirect_uri if creds else suggested_redirect_uri(),
            "suggested_redirect_uri": suggested_redirect_uri(), "custom_redirect_uri": bool(row and row.redirect_uri)}


@router.get("/gmail/oauth-config", tags=["gmail"])
def gmail_get_oauth_config(ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    return _oauth_config_out(db, ctx.org_id)


@router.put("/gmail/oauth-config", tags=["gmail"])
def gmail_put_oauth_config(body: OAuthConfigIn, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    cid = body.client_id.strip()
    if not cid.endswith(".apps.googleusercontent.com"):
        raise HTTPException(422, "Client ID should end with .apps.googleusercontent.com (copy it from Google Cloud Console, Credentials).")
    redirect = (body.redirect_uri or "").strip() or None
    if redirect:
        from urllib.parse import urlparse
        u = urlparse(redirect)
        if u.scheme not in ("http", "https") or not u.netloc or u.fragment:
            raise HTTPException(422, "Redirect URI must be a full http(s) URL.")
    row = db.scalar(select(GoogleOAuthSetting).where(GoogleOAuthSetting.org_id == ctx.org_id))
    secret = (body.client_secret or "").strip()
    if row is None and len(secret) < 8:
        raise HTTPException(422, "Client secret is required.")
    changed = row is None or row.client_id != cid or bool(secret)
    if row is None:
        row = GoogleOAuthSetting(org_id=ctx.org_id, client_id=cid, client_secret_enc=encrypt(secret), redirect_uri=redirect)
        db.add(row)
    else:
        row.client_id, row.redirect_uri = cid, redirect
        if secret:
            row.client_secret_enc = encrypt(secret)
    db.flush()
    reconnect = False
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    if changed and acct and acct.provider == "gmail" and acct.status == "CONNECTED":
        # refresh tokens belong to the previous client; they stop working with the new one
        gmail.mark_revoked(db, acct, "The Google OAuth client was changed. Reconnect Gmail.")
        reconnect = True
    log_activity(db, ctx.org_id, "google_oauth_config_updated", "integration", str(row.id), "Google OAuth client updated", actor=ctx.actor)
    return {**_oauth_config_out(db, ctx.org_id), "reconnect_required": reconnect}


@router.delete("/gmail/oauth-config", tags=["gmail"])
def gmail_delete_oauth_config(ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    row = db.scalar(select(GoogleOAuthSetting).where(GoogleOAuthSetting.org_id == ctx.org_id))
    if row is not None:
        db.delete(row)
        db.flush()
        log_activity(db, ctx.org_id, "google_oauth_config_removed", "integration", str(ctx.org_id), "Google OAuth client removed", actor=ctx.actor)
    return _oauth_config_out(db, ctx.org_id)


class ImapConnectIn(BaseModel):
    email: EmailStr
    app_password: str = Field(min_length=8, max_length=64, repr=False)


@router.post("/gmail/connect-imap", tags=["gmail"])
def gmail_connect_imap(body: ImapConnectIn, ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    """Connect a mailbox with a Google app password over IMAP (read-only). The login is verified before anything is stored."""
    pw = normalize_app_password(body.app_password)
    try:
        with ImapMailbox(str(body.email), pw):
            pass
    except ImapAuthError as e:
        raise HTTPException(400, str(e))
    except ImapError as e:
        raise HTTPException(502, str(e))
    acct = gmail.connect_imap_account(db, ctx.org_id, str(body.email).lower(), pw, user_id=ctx.user.id)
    log_activity(db, ctx.org_id, "gmail_connect_method", "integration", str(acct.id), "IMAP app-password connection set up", actor=ctx.actor)
    return {"ok": True, "account_email": acct.email, "auth_type": "imap"}


def _same_secret(a, b) -> bool:
    """Constant-time compare that cannot raise on non-ASCII cookie/state text."""
    return bool(a) and secrets.compare_digest(str(a).encode(), str(b).encode())


GOOGLE_ERRORS = {
    "access_denied": "Google refused the sign-in: either Cancel was pressed, or this Google account is not allowed to use "
                     "the app yet (while the app's Google consent screen is in Testing, only its listed test users can sign in).",
    "admin_policy_enforced": "Your Google Workspace administrator blocks this app. Ask them to allow it in the Admin console.",
    "org_internal": "This app only accepts Google accounts from its own organization.",
}


def _login_callback(request: Request, db: Session, code: str | None, state: dict | None, error: str | None):
    """'Continue with Google' lands here too (same registered redirect URI). Success hands the session token to the
    frontend in the URL fragment, which browsers never send to servers or put in logs."""
    login = get_settings().frontend_url.rstrip("/") + "/login"
    bind = request.cookies.get(BIND_COOKIE) or ""

    def fail(msg: str, why: str):
        log.warning("Google sign-in failed: %s", why)
        return RedirectResponse(f"{login}?error={quote(msg[:300])}")

    if error:
        resp = fail(GOOGLE_ERRORS.get(error, f"Google sign-in failed ({error})."), f"Google returned error={error}")
    elif not code or state is None:
        resp = fail("Google sign-in was cancelled or expired. Please try again.", "no code/state in callback")
    elif not _same_secret(bind, state.get("bind", "")):
        resp = fail("Google sign-in must start and finish on the same web address. Open "
                    f"{get_settings().frontend_url.rstrip('/')} and click Continue with Google again.",
                    "bind cookie missing or different (sign-in started on another address or browser)")
    else:
        try:
            tok = gclient.exchange_code(code, creds=env_creds())
            jwt_token = complete_login(db, tok, request.headers.get("user-agent") or "")
            resp = RedirectResponse(f"{get_settings().frontend_url.rstrip('/')}/auth/callback#token={jwt_token}")
        except Exception as e:
            db.rollback()
            msg = str(e) if isinstance(e, LoginError) else "Google sign-in failed. Please try again."
            resp = fail(msg, f"{type(e).__name__}: {str(e)[:300]}")
    resp.delete_cookie(BIND_COOKIE, path="/api")
    return resp


@router.get("/gmail/oauth/callback", tags=["gmail"])
def gmail_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                   db: Session = Depends(get_db)):
    base = get_settings().frontend_url.rstrip("/") + "/email-integration"
    try:
        st = read_state(state) if state else None
    except jwt.PyJWTError:
        st = None
    if st is not None and st.get("kind") == "login":
        return _login_callback(request, db, code, st, error)
    if state and st is None:
        return RedirectResponse(f"{base}?error=invalid_state")
    if error or not code or not state:
        return RedirectResponse(f"{base}?error={quote(error or 'authorization_cancelled')}")
    if not _same_secret(request.cookies.get(CONNECT_BIND_COOKIE), st.get("bind", "")):
        resp = RedirectResponse(f"{base}?error={quote('This connection link did not start in this browser. Please click Connect Gmail again.')}")
        resp.delete_cookie(CONNECT_BIND_COOKIE, path="/api")
        return resp
    try:
        tok = gclient.exchange_code(code, creds=get_creds(db, st["org"]))
        email = gclient.email_from_id_token(tok.get("id_token", ""))
        if not email:
            raise gclient.GmailApiError("could not determine the Gmail address")
        gmail.connect_account(db, st["org"], email, tok, user_id=st.get("user"))
    except Exception as e:
        db.rollback()
        resp = RedirectResponse(f"{base}?error={quote(str(e)[:120])}")
    else:
        resp = RedirectResponse(f"{base}?connected=1")
    resp.delete_cookie(CONNECT_BIND_COOKIE, path="/api")
    return resp


@router.post("/gmail/disconnect", tags=["gmail"])
def gmail_disconnect(ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    if acct is None:
        raise HTTPException(404, "No Gmail account connected")
    if acct.refresh_token_enc and acct.provider == "gmail":
        gclient.revoke(decrypt(acct.refresh_token_enc))
    acct.refresh_token_enc = acct.access_token_enc = None
    acct.status = "DISCONNECTED"
    log_activity(db, ctx.org_id, "gmail_disconnected", "integration", str(acct.id), f"Gmail disconnected: {acct.email}", actor=ctx.actor)
    return {"ok": True}


@router.post("/gmail/sync-now", tags=["gmail"])
def gmail_sync_now(ctx: Ctx = Depends(member_ctx), db: Session = Depends(get_db)):
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    if acct is None or acct.status not in ("CONNECTED", "ERROR"):
        raise HTTPException(409, "Gmail is not connected")
    jobs.enqueue(db, "sync_account", {"account_id": str(acct.id)}, org_id=ctx.org_id, dedupe_key=f"sync:{acct.id}")
    return {"ok": True}


class GmailConfigIn(BaseModel):
    sync_frequency_seconds: int = gmail.DEFAULT_SYNC_SECONDS
    labels: list[str] = []
    sender_filters: list[str] = []
    subject_filters: list[str] = []
    processing_start_date: str | None = None


@router.put("/gmail/config", tags=["gmail"])
def gmail_put_config(body: GmailConfigIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    if body.sync_frequency_seconds < gmail.MIN_SYNC_SECONDS:
        raise HTTPException(422, f"sync frequency must be at least {gmail.MIN_SYNC_SECONDS} seconds")
    if body.processing_start_date:
        from datetime import date
        try:
            date.fromisoformat(body.processing_start_date)
        except ValueError:
            raise HTTPException(422, "processing_start_date must be YYYY-MM-DD")
    save_rules(db, ctx.org_id, {"label_filters": body.labels, "sender_filters": body.sender_filters,
                                "subject_filters": body.subject_filters, "processing_start_date": body.processing_start_date})
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    if acct:
        acct.config = {**(acct.config or {}), "sync_frequency_seconds": body.sync_frequency_seconds}
    return _gmail_config(db, ctx.org_id, acct)


@router.get("/gmail/labels", tags=["gmail"])
def gmail_labels(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    acct = gmail.get_account(db, ctx.org_id, ctx.user.id)
    if acct is None or acct.status != "CONNECTED":
        return []
    try:
        if acct.provider == "imap":
            with open_mailbox(acct) as mb:
                return [{"id": n, "name": n} for n in mb.list_folders()]
        return [{"id": l["id"], "name": l["name"]} for l in gmail.client_for(db, acct).list_labels()]
    except gclient.GmailAuthRevoked as e:
        gmail.mark_revoked(db, acct, str(e))
        return []
    except gclient.GmailApiError as e:
        raise HTTPException(502, str(e))


@router.post("/webhooks/gmail/pubsub", tags=["gmail"], include_in_schema=False)
async def pubsub_push(request: Request, db: Session = Depends(get_db)):
    """Gmail push via Pub/Sub. The push request carries a Google-signed OIDC token which we verify (signature, audience, SA)."""
    from ..services.gmail.pubsub import verify_push, parse_push
    s = get_settings()
    if not s.pubsub_push_audience:
        raise HTTPException(404)
    verify_push(request.headers.get("authorization", ""), s.pubsub_push_audience, s.pubsub_push_service_account)
    email, _history = parse_push(await request.json())
    for acct in db.scalars(select(ConnectedEmailAccount).where(ConnectedEmailAccount.email == email,
                                                              ConnectedEmailAccount.provider == "gmail",
                                                              ConnectedEmailAccount.status == "CONNECTED")):
        jobs.enqueue(db, "sync_account", {"account_id": str(acct.id)}, org_id=acct.org_id, dedupe_key=f"sync:{acct.id}")
    return {"ok": True}


# ===================================================== Truckstop
class CredsIn(BaseModel):
    environment: str = "integration"
    client_id: str | None = None
    client_secret: str | None = None
    username: str | None = None
    password: str | None = None
    post_as_user_id: str | None = None


@router.get("/truckstop/status", tags=["truckstop"])
def ts_status(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    integ = ts.get_integration(db, ctx.org_id)
    h = ts.health(db, ctx.org_id)
    return {"configured": ts.is_configured(integ), "environment": integ.environment if integ else "integration",
            "auth_status": h["auth_status"], "health": h["health"],
            "last_success_at": integ.last_success_at if integ else None, "last_failure_at": integ.last_failure_at if integ else None,
            "post_as_user_id": integ.post_as_user_id if integ else None,
            "client_id_masked": integ.client_id_masked if integ else None, "username": integ.username_display if integ else None,
            # token management (values only, never the tokens themselves)
            "token": {"has_access_token": bool(integ and integ.access_token_enc),
                      "access_token_expires_at": integ.access_token_expires_at if integ else None,
                      "has_refresh_token": bool(integ and integ.refresh_token_enc)}}


@router.post("/truckstop/token/renew", tags=["truckstop"])
def ts_renew_token(ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    """Get a fresh access token now (refresh-token grant, falling back to the password grant). Shows token handling working."""
    db.commit()
    try:
        client = ts.get_client(db, ctx.org_id)
        if getattr(client, "is_mock", False):
            return {"ok": True, "message": "Mock adapter active (no real token).", "status": ts_status(ctx, db)}
        client.tokens.get_access_token(force_refresh=True)
        ok, msg = True, "New access token obtained from Truckstop."
    except Exception as e:  # noqa: BLE001 - reported to the admin
        ok, msg = False, f"Token renewal failed: {e}"
    db.expire_all()
    log_activity(db, ctx.org_id, "truckstop_token_renewed" if ok else "truckstop_token_failed", "integration", None, msg,
                 actor=ctx.actor)
    db.commit()
    return {"ok": ok, "message": msg, "status": ts_status(ctx, db)}


@router.put("/truckstop/credentials", tags=["truckstop"])
def ts_put_creds(body: CredsIn, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    try:
        ts.save_credentials(db, ctx.org_id, environment=body.environment, client_id=body.client_id,
                            client_secret=body.client_secret, username=body.username, password=body.password,
                            post_as_user_id=body.post_as_user_id)
    except ValueError as e:
        raise HTTPException(422, str(e))
    log_activity(db, ctx.org_id, "truckstop_credentials_updated", "integration", None,
                 f"Truckstop credentials updated ({body.environment})", actor=ctx.actor)
    return ts_status(ctx, db)


@router.post("/truckstop/test", tags=["truckstop"])
def ts_test(ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    db.commit()
    ok, msg = ts.test_connection(db, ctx.org_id)
    return {"ok": ok, "message": msg}


@router.get("/truckstop/errors", tags=["truckstop"])
def ts_errors(page: int = Query(1, ge=1), ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    stmt = select(TruckstopApiRequest).where(TruckstopApiRequest.org_id == ctx.org_id, TruckstopApiRequest.error_message.is_not(None))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(TruckstopApiRequest.created_at.desc()).offset((page - 1) * 25).limit(25)).all()
    return {"items": [{"id": str(r.id), "created_at": r.created_at, "operation": r.operation, "http_status": r.http_status,
                       "error_message": r.error_message, "load_id": str(r.load_id) if r.load_id else None} for r in rows],
            "total": total}


@router.get("/truckstop/mapping", tags=["truckstop"])
def ts_get_mapping(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    integ = ts.get_integration(db, ctx.org_id)
    return merged_mapping(integ.mapping_config if integ else None)


@router.put("/truckstop/mapping", tags=["truckstop"])
def ts_put_mapping(body: dict, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    allowed = set(merged_mapping({}).keys())
    bad = set(body) - allowed
    if bad:
        raise HTTPException(422, f"unknown mapping keys: {sorted(bad)}")
    integ = ts.get_integration(db, ctx.org_id)
    if integ is None:
        integ = TruckstopIntegration(org_id=ctx.org_id, auth_status="UNCONFIGURED", mapping_config={})
        db.add(integ)
    integ.mapping_config = body
    log_activity(db, ctx.org_id, "truckstop_mapping_updated", "integration", None, "Truckstop mapping updated", actor=ctx.actor)
    return merged_mapping(body)


@router.get("/truckstop/reference", tags=["truckstop"])
def ts_reference(ctx: Ctx = Depends(current_ctx)):
    return {"equipment_types": [{"id": i, "code": c, "description": d} for i, c, d in EQUIPMENT_TYPES],
            "commodities": [{"id": i, "name": n} for i, n in COMMODITIES],
            "equipment_options": [{"id": i, "code": c, "definition": d} for i, c, d in EQUIPMENT_OPTIONS]}


# ===================================================== LLM providers
class LLMIn(BaseModel):
    label: str
    provider: str
    model: str
    api_key: str | None = None
    base_url: str | None = None


def _llm_dict(c: LLMConfiguration):
    return {"id": str(c.id), "label": c.label, "provider": c.provider, "model": c.model, "base_url": c.base_url,
            "api_key_masked": c.api_key_masked, "is_active": c.is_active, "is_fallback": c.is_fallback, "created_at": c.created_at}


def _validate_llm(body: LLMIn):
    keys = {p["key"]: p for p in PROVIDERS}
    if body.provider not in keys:
        raise HTTPException(422, f"provider must be one of {list(keys)}")
    if keys[body.provider]["needs_base_url"] and not body.base_url:
        raise HTTPException(422, "base_url is required for this provider")
    if body.base_url and not body.base_url.lower().startswith("https://") and not body.base_url.startswith("http://localhost"):
        raise HTTPException(422, "base_url must use https")


@router.get("/llm/providers", tags=["llm"])
def llm_providers(ctx: Ctx = Depends(current_ctx)):
    return PROVIDERS


@router.get("/llm/configs", tags=["llm"])
def llm_list(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    return [_llm_dict(c) for c in db.scalars(select(LLMConfiguration).where(LLMConfiguration.org_id == ctx.org_id)
                                              .order_by(LLMConfiguration.created_at))]


@router.post("/llm/configs", tags=["llm"])
def llm_create(body: LLMIn, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    _validate_llm(body)
    if not body.api_key:
        raise HTTPException(422, "api_key is required")
    first = db.scalar(select(func.count()).select_from(LLMConfiguration).where(LLMConfiguration.org_id == ctx.org_id)) == 0
    c = LLMConfiguration(org_id=ctx.org_id, label=body.label, provider=body.provider, model=body.model, base_url=body.base_url,
                         api_key_enc=encrypt(body.api_key), api_key_masked=mask(body.api_key) or "", is_active=first)
    db.add(c)
    db.flush()
    log_activity(db, ctx.org_id, "llm_added", "integration", str(c.id), f"AI provider added: {body.provider}/{body.model}", actor=ctx.actor)
    return _llm_dict(c)


def _cfg(db, ctx, cid) -> LLMConfiguration:
    c = db.scalar(select(LLMConfiguration).where(LLMConfiguration.id == cid, LLMConfiguration.org_id == ctx.org_id))
    if c is None:
        raise HTTPException(404, "Not found")
    return c


@router.put("/llm/configs/{cid}", tags=["llm"])
def llm_update(cid: str, body: LLMIn, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    _validate_llm(body)
    c = _cfg(db, ctx, cid)
    c.label, c.provider, c.model, c.base_url = body.label, body.provider, body.model, body.base_url
    if body.api_key:
        c.api_key_enc, c.api_key_masked = encrypt(body.api_key), mask(body.api_key) or ""
    return _llm_dict(c)


@router.delete("/llm/configs/{cid}", tags=["llm"])
def llm_delete(cid: str, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    db.delete(_cfg(db, ctx, cid))
    return {"ok": True}


@router.post("/llm/configs/{cid}/activate", tags=["llm"])
def llm_activate(cid: str, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    c = _cfg(db, ctx, cid)
    for o in db.scalars(select(LLMConfiguration).where(LLMConfiguration.org_id == ctx.org_id, LLMConfiguration.is_active.is_(True))):
        o.is_active = False
    db.flush()
    c.is_active, c.is_fallback = True, False  # the active provider cannot also be the backup
    return _llm_dict(c)


@router.post("/llm/configs/{cid}/fallback", tags=["llm"])
def llm_set_fallback(cid: str, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    """Make this provider the backup: used automatically when the active provider fails (rate limit, outage, bad key...)."""
    c = _cfg(db, ctx, cid)
    if c.is_active:
        raise HTTPException(422, "The active provider cannot also be the backup. Activate a different provider first.")
    for o in db.scalars(select(LLMConfiguration).where(LLMConfiguration.org_id == ctx.org_id, LLMConfiguration.is_fallback.is_(True))):
        o.is_fallback = False
    db.flush()
    c.is_fallback = True
    log_activity(db, ctx.org_id, "llm_backup_set", "integration", str(c.id), f"Backup AI provider set: {c.provider}/{c.model}", actor=ctx.actor)
    return _llm_dict(c)


@router.delete("/llm/configs/{cid}/fallback", tags=["llm"])
def llm_clear_fallback(cid: str, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    c = _cfg(db, ctx, cid)
    c.is_fallback = False
    return _llm_dict(c)


@router.post("/llm/configs/{cid}/test", tags=["llm"])
def llm_test(cid: str, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    c = _cfg(db, ctx, cid)
    try:
        LLMClient(c.provider, c.model, decrypt(c.api_key_enc), c.base_url).test()
        return {"ok": True, "message": "Provider responded correctly."}
    except LLMError as e:
        return {"ok": False, "message": str(e)[:300]}


# ===================================================== rules
@router.get("/rules", tags=["rules"])
def rules_get(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    return get_rules(db, ctx.org_id)


@router.put("/rules", tags=["rules"])
def rules_put(body: dict, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    from ..services.rules import DEFAULT_RULES
    from ..fields import FIELD_KEYS
    # policy/processing are saved only via /api/policy, /api/processing; the clear's state only by the scheduler
    body = {k: v for k, v in body.items() if k not in ("policy", "processing", "daily_clear_last_cutoff",
                                                       "dashboard_since", "ai_prices", "ai_outage")}
    bad = set(body) - set(DEFAULT_RULES)
    if bad:
        raise HTTPException(422, f"unknown rule keys: {sorted(bad)}")
    rf = body.get("required_fields")
    if rf is not None and (not isinstance(rf, list) or set(rf) - set(FIELD_KEYS)):
        raise HTTPException(422, "required_fields must be a list of valid field keys")
    mc = body.get("min_confidence")
    if mc is not None and not (isinstance(mc, (int, float)) and 0 <= mc <= 1):
        raise HTTPException(422, "min_confidence must be between 0 and 1")
    if "daily_clear" in body:
        from ..services import daily_clear
        dc = {**daily_clear.DEFAULTS, **(body["daily_clear"] if isinstance(body["daily_clear"], dict) else {})}
        problem = daily_clear.valid_settings(body["daily_clear"]) or daily_clear.valid_settings(dc)
        if problem:
            raise HTTPException(422, problem)
        body["daily_clear"] = {k: dc[k] for k in daily_clear.DEFAULTS} | {"enabled": bool(dc["enabled"])}
    out = save_rules(db, ctx.org_id, body)
    log_activity(db, ctx.org_id, "rules_updated", "rules", None, "Automation rules updated", actor=ctx.actor,
                 meta={"auto_posting_enabled": out["auto_posting_enabled"]})
    return out
