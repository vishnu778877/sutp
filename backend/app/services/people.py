"""One company (single tenant), several people. Each person has a role, their own mailbox, their own Truckstop number
series (Chris 1xxx, Ben 2xxx, ...) and a posting switch. New people who sign in with Google join the company as users,
with posting held until an admin turns it on."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ..models import ConnectedEmailAccount, Organization, OrganizationMember, User
from .activity import log_activity


def company(db: Session) -> Organization | None:
    """The organization everyone works in (the oldest one)."""
    return db.scalar(select(Organization).order_by(Organization.created_at).limit(1))


def next_series(db: Session, org_id) -> int:
    return (db.scalar(select(func.max(OrganizationMember.load_series)).where(OrganizationMember.org_id == org_id)) or 0) + 1


def add_member(db: Session, org_id, user: User, role: str, *, auto_post: bool, series: bool = True,
               actor: str = "system") -> OrganizationMember:
    m = OrganizationMember(org_id=org_id, user_id=user.id, role=role, auto_post=auto_post,
                           load_series=next_series(db, org_id) if series else None)
    db.add(m)
    db.flush()
    log_activity(db, org_id, "user_joined", "user", str(user.id),
                 f"{user.email} joined as {role}" + (f", number series {m.load_series}" if m.load_series else "")
                 + ("" if auto_post else "; posting held until an admin turns it on"), actor=actor)
    return m


def mailbox_of(db: Session, org_id, user_id) -> ConnectedEmailAccount | None:
    return db.scalar(select(ConnectedEmailAccount).where(ConnectedEmailAccount.org_id == org_id,
                                                         ConnectedEmailAccount.user_id == user_id)
                     .order_by(ConnectedEmailAccount.created_at.desc()).limit(1))
