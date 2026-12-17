"""'Continue with Google': one consent screen that signs the user in and connects their Gmail (read-only).

Single company: a new Google user joins it as a user (own mailbox, own number series, posting held); only the very
first sign-in creates the organization. Returning users are matched by verified email.
The login flow shares the Gmail OAuth callback, so only one redirect URI has to be registered with Google."""
import secrets
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import email_domain_allowed, get_settings
from ..models import Organization, OrganizationMember, User, UserSession
from ..security import create_token, hash_password
from .activity import log_activity
from . import people
from .env_defaults import setup_new_org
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
        user = User(email=email, full_name=name, password_hash=hash_password(secrets.token_urlsafe(32)))  # no usable password
        org = people.company(db)
        if org is not None:  # join the company as a user; their loads wait until an admin turns posting on for them
            db.add(user)
            db.flush()
            people.add_member(db, org.id, user, "member", auto_post=False, actor=email)
        else:  # the very first sign-in sets the organization up
            org = Organization(name=name or email)
            db.add_all([org, user])
            db.flush()
            db.add(OrganizationMember(org_id=org.id, user_id=user.id, role="owner", load_series=1))
            db.flush()  # sessions here run with autoflush off; the membership lookup below must see it
            log_activity(db, org.id, "user_registered", "user", str(user.id), f"Organization created by {email} (Google sign-in)", actor=email)
            setup_new_org(db, org.id)  # the server's AI / Truckstop settings, if configured
    elif not user.is_active:
        raise LoginError("This account is disabled.")
    member = db.scalar(select(OrganizationMember).where(OrganizationMember.user_id == user.id).order_by(OrganizationMember.created_at))
    if member is None:
        raise LoginError("Account has no organization.")
    # Read the mailbox they just authorized: everyone's own (the platform owner's only while they are the only person).
    alone = not db.scalar(select(OrganizationMember.id).where(OrganizationMember.org_id == member.org_id,
                                                              OrganizationMember.user_id != user.id).limit(1))
    if member.role != "viewer" and (member.role != "owner" or alone):
        try:
            gmail.connect_account(db, member.org_id, email, tok, user_id=user.id)
        except gclient.GmailApiError as e:
            raise LoginError(str(e))
    sess = UserSession(org_id=member.org_id, user_id=user.id, user_agent=user_agent[:300])
    db.add(sess)
    db.flush()
    return create_token(user.id, member.org_id, sess.id)
