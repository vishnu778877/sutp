"""'Continue with Google': one consent screen that signs the user in and connects their Gmail (read-only).

New Google users get their own organization (they become its owner); returning users are matched by verified email.
The login flow shares the Gmail OAuth callback, so only one redirect URI has to be registered with Google."""
import secrets
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import email_domain_allowed, get_settings
from ..models import Organization, OrganizationMember, User, UserSession
from ..security import create_token, hash_password
from .activity import log_activity
from .env_defaults import seed_org_from_env
from .gmail import client as gclient
from .gmail import service as gmail

LOGIN_SCOPES = gclient.SCOPES + ["profile"]
BIND_COOKIE = "g_login_bind"


class LoginError(Exception):
    """Message is safe to show to the user."""


def complete_login(db: Session, tok: dict, user_agent: str = "") -> str:
    """Turn a Google token response into an app session JWT, creating the user/organization and connecting Gmail as needed."""
    claims = gclient.id_token_claims(tok.get("id_token", ""))
    email = (claims.get("email") or "").lower()
    if not email or claims.get("email_verified") is not True:
        raise LoginError("Google did not confirm this email address.")
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        if not get_settings().allow_signup and db.scalar(select(User.id).limit(1)):
            raise LoginError(f"{email} has no account here and sign-up is disabled. Sign in with an existing account, "
                             "or ask an administrator to add this email.")
        if db.scalar(select(User.id).limit(1)) is not None and not email_domain_allowed(email):
            raise LoginError("Your email domain is not approved to create an account; ask an administrator.")
        name = (claims.get("name") or "").strip()
        org = Organization(name=name or email)
        user = User(email=email, full_name=name, password_hash=hash_password(secrets.token_urlsafe(32)))  # no usable password
        db.add_all([org, user])
        db.flush()
        db.add(OrganizationMember(org_id=org.id, user_id=user.id, role="owner"))
        db.flush()  # sessions here run with autoflush off; the membership lookup below must see it
        log_activity(db, org.id, "user_registered", "user", str(user.id), f"Organization created by {email} (Google sign-in)", actor=email)
        seed_org_from_env(db, org.id)  # new organizations start with the server's AI / Truckstop settings, if configured
    elif not user.is_active:
        raise LoginError("This account is disabled.")
    member = db.scalar(select(OrganizationMember).where(OrganizationMember.user_id == user.id).order_by(OrganizationMember.created_at))
    if member is None:
        raise LoginError("Account has no organization.")
    # Connect the mailbox they just authorized, but never swap out a different mailbox the organization already uses.
    acct = gmail.get_account(db, member.org_id)
    if member.role in ("owner", "admin") and (acct is None or acct.email == email):
        try:
            gmail.connect_account(db, member.org_id, email, tok)
        except gclient.GmailApiError as e:
            raise LoginError(str(e))
    sess = UserSession(org_id=member.org_id, user_id=user.id, user_agent=user_agent[:300])
    db.add(sess)
    db.flush()
    return create_token(user.id, member.org_id, sess.id)
