import secrets
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..config import email_domain_allowed, get_settings
from ..db import get_db
from ..models import Organization, OrganizationMember, User, UserSession
from ..security import create_token, hash_password, signed_state, verify_password
from ..services import people
from ..services.activity import log_activity
from ..services.gmail import client as gclient
from ..services.gmail.oauth_config import env_creds
from ..services.env_defaults import setup_new_org
from ..services.google_login import BIND_COOKIE, LOGIN_SCOPES
from .deps import Ctx, admin_ctx, auth_rate_limit, current_ctx, owner_ctx

router = APIRouter(tags=["auth"])


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    full_name: str = ""
    organization_name: str = Field(min_length=1, max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


def _auth_response(db, user, org, role, request):
    sess = UserSession(org_id=org.id, user_id=user.id, user_agent=(request.headers.get("user-agent") or "")[:300])
    db.add(sess)
    db.flush()
    return {"access_token": create_token(user.id, org.id, sess.id), "token_type": "bearer",
            "user": {"id": str(user.id), "email": user.email, "full_name": user.full_name, "role": role},
            "organization": {"id": str(org.id), "name": org.name}}


@router.post("/auth/register", dependencies=[Depends(auth_rate_limit)])
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    s, has_users = get_settings(), db.scalar(select(User.id).limit(1)) is not None
    if not s.allow_signup and has_users:
        raise HTTPException(403, "Sign-up is disabled; ask an administrator for an account")
    if not s.allow_password_signup and has_users:
        raise HTTPException(403, "Sign up with a password is turned off. Use Continue with Google, or ask an administrator for an account.")
    if has_users and not email_domain_allowed(body.email):
        raise HTTPException(403, "Sign-up is limited to approved email domains; ask an administrator for an account")
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise HTTPException(409, "An account with this email already exists")
    org = Organization(name=body.organization_name)
    user = User(email=body.email.lower(), full_name=body.full_name, password_hash=hash_password(body.password))
    db.add_all([org, user])
    db.flush()
    db.add(OrganizationMember(org_id=org.id, user_id=user.id, role="owner"))
    log_activity(db, org.id, "user_registered", "user", str(user.id), f"Organization created by {user.email}", actor=user.email)
    setup_new_org(db, org.id)
    return _auth_response(db, user, org, "owner", request)


@router.post("/auth/login", dependencies=[Depends(auth_rate_limit)])
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password")
    m = db.scalar(select(OrganizationMember).where(OrganizationMember.user_id == user.id).order_by(OrganizationMember.created_at))
    if m is None:
        raise HTTPException(403, "Account has no organization")
    return _auth_response(db, user, db.get(Organization, m.org_id), m.role, request)


@router.get("/auth/providers")
def providers():
    """Which sign-in methods the login page should offer."""
    return {"password": True, "google": env_creds() is not None, "password_signup": get_settings().allow_password_signup}


@router.get("/auth/google/start", dependencies=[Depends(auth_rate_limit)])
def google_start():
    """Browser navigation target for 'Continue with Google'. A cookie binds the flow to this browser (login-CSRF protection)."""
    creds = env_creds()
    if creds is None:
        raise HTTPException(503, "Google sign-in is not set up on this server.")
    bind = secrets.token_urlsafe(24)
    resp = RedirectResponse(gclient.authorization_url(signed_state({"kind": "login", "bind": bind}), creds, LOGIN_SCOPES))
    resp.set_cookie(BIND_COOKIE, bind, max_age=600, path="/api", httponly=True, samesite="lax",
                    secure=get_settings().frontend_url.startswith("https://"))
    return resp


class LogoutIn(BaseModel):
    everywhere: bool = False


@router.post("/auth/logout")
def logout(body: LogoutIn | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    """Ends this browser's session only (other devices stay signed in), or every session with everywhere=true. While the
    platform owner is logged in as someone, only that "Log in as" session ends (the person's own sessions are untouched)."""
    from datetime import datetime, timezone
    q = select(UserSession).where(UserSession.user_id == ctx.user.id, UserSession.revoked_at.is_(None))
    if not (body and body.everywhere) or ctx.impersonator is not None:
        q = q.where(UserSession.id == ctx.session_id)
    for s in db.scalars(q):
        s.revoked_at = datetime.now(timezone.utc)
    return {"ok": True}


@router.post("/auth/refresh")
def refresh(ctx: Ctx = Depends(current_ctx)):
    """A fresh token for the same session, so a signed-in browser stays signed in for as long as it is used. A session
    that was signed out (revoked) cannot be refreshed."""
    return {"access_token": create_token(ctx.user.id, ctx.org_id, ctx.session_id), "token_type": "bearer"}


def _member(db, org_id, user_id) -> OrganizationMember | None:
    return db.scalar(select(OrganizationMember).where(OrganizationMember.org_id == org_id, OrganizationMember.user_id == user_id))


@router.get("/auth/me")
def me(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    m = _member(db, ctx.org_id, ctx.user.id)
    imp = ctx.impersonator
    return {"user": {"id": str(ctx.user.id), "email": ctx.user.email, "full_name": ctx.user.full_name, "role": ctx.role,
                     "series": m.load_series if m else None},
            "organization": {"id": str(ctx.org.id), "name": ctx.org.name},
            "impersonator": {"email": imp.email, "full_name": imp.full_name} if imp else None}


class UserIn(BaseModel):
    email: EmailStr
    full_name: str = ""
    password: str | None = Field(default=None, min_length=10, max_length=200)  # none: signs in with Google only
    role: str = "member"
    auto_post: bool = False


class UserPatch(BaseModel):
    role: str | None = None
    auto_post: bool | None = None
    full_name: str | None = Field(default=None, max_length=200)
    series: int | None = Field(default=None, ge=1, le=99)  # agent code: the first digits of their Truckstop numbers


ASSIGNABLE = ("admin", "member", "viewer")  # "owner" is the platform owner only, never given through the API


def _user_out(db, u: User, m: OrganizationMember) -> dict:
    acct = people.mailbox_of(db, m.org_id, u.id)
    last = db.scalar(select(func.max(UserSession.created_at)).where(UserSession.user_id == u.id,
                                                                    UserSession.impersonated_by.is_(None)))
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": m.role, "created_at": u.created_at,
            "series": m.load_series, "auto_post": m.auto_post, "active": u.is_active, "last_sign_in": last,
            "mailbox": {"email": acct.email, "status": acct.status} if acct else None}


@router.get("/users")
def list_users(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    rows = db.execute(select(User, OrganizationMember).join(OrganizationMember, OrganizationMember.user_id == User.id)
                      .where(OrganizationMember.org_id == ctx.org_id).order_by(User.created_at)).all()
    return [_user_out(db, u, m) for u, m in rows]


@router.post("/users")
def create_user(body: UserIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    if body.role not in ASSIGNABLE:
        raise HTTPException(422, "role must be admin, member or viewer")
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise HTTPException(409, "A user with this email already exists")
    u = User(email=body.email.lower(), full_name=body.full_name,
             password_hash=hash_password(body.password or secrets.token_urlsafe(32)))
    db.add(u)
    db.flush()
    m = people.add_member(db, ctx.org_id, u, body.role, auto_post=body.auto_post, series=body.role != "viewer", actor=ctx.actor)
    log_activity(db, ctx.org_id, "user_created", "user", str(u.id), f"User {u.email} added as {body.role}", actor=ctx.actor)
    return _user_out(db, u, m)


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    m = _member(db, ctx.org_id, user_id)
    if m is None:
        raise HTTPException(404, "User not found")
    u = db.get(User, m.user_id)
    if m.role == "owner" and ctx.role != "owner":
        raise HTTPException(403, "Only the platform owner can change the platform owner")
    changes = []
    if body.role is not None and body.role != m.role:
        if body.role not in ASSIGNABLE:
            raise HTTPException(422, "role must be admin, member or viewer")
        if m.role == "owner":
            raise HTTPException(400, "The platform owner's role cannot be changed")
        if str(m.user_id) == str(ctx.user.id):
            raise HTTPException(400, "You cannot change your own role")
        if body.role != "viewer" and m.load_series is None:
            m.load_series = people.next_series(db, ctx.org_id)
        changes.append(f"role {m.role} -> {body.role}")
        m.role = body.role
    if body.auto_post is not None and body.auto_post != m.auto_post:
        m.auto_post = body.auto_post
        changes.append("posting " + ("on" if body.auto_post else "held"))
    if body.series is not None and body.series != m.load_series:
        taken = db.scalar(select(User.email).join(OrganizationMember, OrganizationMember.user_id == User.id)
                          .where(OrganizationMember.org_id == ctx.org_id, OrganizationMember.load_series == body.series,
                                 OrganizationMember.user_id != m.user_id))
        if taken:
            raise HTTPException(409, f"Code {body.series} is already used by {taken}")
        changes.append(f"code {m.load_series} -> {body.series}")
        m.load_series = body.series
    if body.full_name is not None and body.full_name != u.full_name:
        u.full_name = body.full_name
        changes.append("name")
    if changes:
        log_activity(db, ctx.org_id, "user_updated", "user", str(u.id), f"{u.email}: " + ", ".join(changes), actor=ctx.actor)
        if body.auto_post:  # loads that were waiting for this person's switch go out now
            from ..services.orchestrator import sweep_ready_loads
            db.flush()
            try:
                sweep_ready_loads(db)
            except Exception:
                pass
    db.flush()
    return _user_out(db, u, m)


@router.delete("/users/{user_id}")
def delete_user(user_id: str, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    m = _member(db, ctx.org_id, user_id)
    if m is None:
        raise HTTPException(404, "User not found")
    if str(m.user_id) == str(ctx.user.id):
        raise HTTPException(400, "You cannot remove yourself")
    if m.role == "owner":
        raise HTTPException(400, "The owner cannot be removed")
    acct = people.mailbox_of(db, ctx.org_id, m.user_id)
    if acct is not None and acct.status != "DISCONNECTED":  # stop reading their mailbox
        acct.refresh_token_enc = acct.access_token_enc = None
        acct.status = "DISCONNECTED"
    db.delete(m)
    log_activity(db, ctx.org_id, "user_removed", "user", user_id, "User removed", actor=ctx.actor)
    return {"ok": True}


@router.post("/users/{user_id}/login-as")
def login_as(user_id: str, request: Request, ctx: Ctx = Depends(owner_ctx), db: Session = Depends(get_db)):
    """The platform owner opens the app as this person (to see exactly what they see). Everything done in that session
    is recorded as 'owner (as person)'. Signing out of it ends only that session."""
    if ctx.impersonator is not None:
        raise HTTPException(400, "Return to your own account first")
    m = _member(db, ctx.org_id, user_id)
    if m is None:
        raise HTTPException(404, "User not found")
    if str(m.user_id) == str(ctx.user.id):
        raise HTTPException(400, "That is you")
    u = db.get(User, m.user_id)
    if not u.is_active:
        raise HTTPException(400, "This account is disabled")
    sess = UserSession(org_id=ctx.org_id, user_id=u.id, impersonated_by=ctx.user.id,
                       user_agent=(request.headers.get("user-agent") or "")[:300])
    db.add(sess)
    db.flush()
    log_activity(db, ctx.org_id, "login_as", "user", str(u.id), f"{ctx.user.email} logged in as {u.email}", actor=ctx.user.email)
    return {"access_token": create_token(u.id, ctx.org_id, sess.id), "token_type": "bearer",
            "user": {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": m.role},
            "organization": {"id": str(ctx.org.id), "name": ctx.org.name}}
