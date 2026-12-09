import secrets
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import email_domain_allowed, get_settings
from ..db import get_db
from ..models import Organization, OrganizationMember, User, UserSession
from ..security import create_token, hash_password, signed_state, verify_password
from ..services.activity import log_activity
from ..services.gmail import client as gclient
from ..services.gmail.oauth_config import env_creds
from ..services.env_defaults import seed_org_from_env
from ..services.google_login import BIND_COOKIE, LOGIN_SCOPES
from .deps import Ctx, admin_ctx, auth_rate_limit, current_ctx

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
    seed_org_from_env(db, org.id)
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
    """Ends this browser's session only (other devices stay signed in), or every session with everywhere=true."""
    from datetime import datetime, timezone
    q = select(UserSession).where(UserSession.user_id == ctx.user.id, UserSession.revoked_at.is_(None))
    if not (body and body.everywhere):
        q = q.where(UserSession.id == ctx.session_id)
    for s in db.scalars(q):
        s.revoked_at = datetime.now(timezone.utc)
    return {"ok": True}


@router.post("/auth/refresh")
def refresh(ctx: Ctx = Depends(current_ctx)):
    """A fresh token for the same session, so a signed-in browser stays signed in for as long as it is used. A session
    that was signed out (revoked) cannot be refreshed."""
    return {"access_token": create_token(ctx.user.id, ctx.org_id, ctx.session_id), "token_type": "bearer"}


@router.get("/auth/me")
def me(ctx: Ctx = Depends(current_ctx)):
    return {"user": {"id": str(ctx.user.id), "email": ctx.user.email, "full_name": ctx.user.full_name, "role": ctx.role},
            "organization": {"id": str(ctx.org.id), "name": ctx.org.name}}


class UserIn(BaseModel):
    email: EmailStr
    full_name: str = ""
    password: str = Field(min_length=10, max_length=200)
    role: str = "member"


@router.get("/users")
def list_users(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)):
    rows = db.execute(select(User, OrganizationMember).join(OrganizationMember, OrganizationMember.user_id == User.id)
                      .where(OrganizationMember.org_id == ctx.org_id).order_by(User.created_at)).all()
    return [{"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": m.role, "created_at": u.created_at} for u, m in rows]


@router.post("/users")
def create_user(body: UserIn, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    if body.role not in ("admin", "member", "viewer"):
        raise HTTPException(422, "role must be admin, member or viewer")
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise HTTPException(409, "A user with this email already exists")
    u = User(email=body.email.lower(), full_name=body.full_name, password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    db.add(OrganizationMember(org_id=ctx.org_id, user_id=u.id, role=body.role))
    log_activity(db, ctx.org_id, "user_created", "user", str(u.id), f"User {u.email} added as {body.role}", actor=ctx.user.email)
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": body.role, "created_at": u.created_at}


@router.delete("/users/{user_id}")
def delete_user(user_id: str, ctx: Ctx = Depends(admin_ctx), db: Session = Depends(get_db)):
    m = db.scalar(select(OrganizationMember).where(OrganizationMember.org_id == ctx.org_id, OrganizationMember.user_id == user_id))
    if m is None:
        raise HTTPException(404, "User not found")
    if str(m.user_id) == str(ctx.user.id):
        raise HTTPException(400, "You cannot remove yourself")
    if m.role == "owner":
        raise HTTPException(400, "The owner cannot be removed")
    db.delete(m)
    log_activity(db, ctx.org_id, "user_removed", "user", user_id, "User removed", actor=ctx.user.email)
    return {"ok": True}
