import time
from collections import defaultdict, deque
from dataclasses import dataclass
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy.orm import Session
from ..config import get_settings
from ..db import get_db
from ..models import Organization, OrganizationMember, User, UserSession
from ..security import decode_token

bearer = HTTPBearer(auto_error=False)
ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}


@dataclass
class Ctx:
    user: User
    org: Organization
    role: str
    db: Session
    session_id: str | None = None
    impersonator: User | None = None  # the platform owner, when they use "Log in as"

    @property
    def org_id(self):
        return self.org.id

    @property
    def actor(self) -> str:
        """Who did it, for activity logs: 'owner@x (as ben@y)' while the platform owner is logged in as someone."""
        return f"{self.impersonator.email} (as {self.user.email})" if self.impersonator else self.user.email

    @property
    def sees_all(self) -> bool:
        """Admins (leads) and the platform owner see every load; users see the loads from their own mailbox."""
        return ROLE_RANK[self.role] >= ROLE_RANK["admin"]


def current_ctx(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(bearer),
                db: Session = Depends(get_db)) -> Ctx:
    if cred is None:
        raise HTTPException(401, "Not authenticated")
    try:
        data = decode_token(cred.credentials)
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired token")
    sess = db.get(UserSession, data["sid"])
    if sess is None or sess.revoked_at is not None:
        raise HTTPException(401, "Session ended")
    user = db.get(User, data["sub"])
    member = db.query(OrganizationMember).filter_by(user_id=data["sub"], org_id=data["org"]).first()
    if user is None or not user.is_active or member is None:
        raise HTTPException(401, "Account disabled")
    imp = db.get(User, sess.impersonated_by) if sess.impersonated_by else None
    ctx = Ctx(user, db.get(Organization, data["org"]), member.role, db, str(sess.id), imp)
    request.state.ctx = ctx
    return ctx


def require_role(min_role: str):
    def dep(ctx: Ctx = Depends(current_ctx)) -> Ctx:
        if ROLE_RANK[ctx.role] < ROLE_RANK[min_role]:
            raise HTTPException(403, f"Requires {min_role} role")
        return ctx
    return dep


member_ctx = require_role("member")
admin_ctx = require_role("admin")
owner_ctx = require_role("owner")  # the platform owner: Truckstop / AI / Google settings, "Log in as"


def own_loads(stmt, ctx: Ctx):
    """Limit a Load query to what this person may see."""
    from ..models import Load
    return stmt if ctx.sees_all else stmt.where(Load.owner_user_id == ctx.user.id)


# ---- tiny in-memory rate limiter (per user/IP). For multi-replica deployments put a gateway limiter in front. ----
_hits: dict[str, deque] = defaultdict(deque)


def client_ip(request: Request) -> str:
    """The real caller. Behind our own frontend/proxy every request arrives from a local address, which would put all users
    in one rate-limit bucket, so X-Forwarded-For is honoured only when the direct peer is loopback/private (a trusted hop)."""
    peer = request.client.host if request.client else "?"
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd and _is_local(peer):
        return fwd.split(",")[0].strip() or peer
    return peer


def _is_local(host: str) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def rate_limit(request: Request):
    limit = get_settings().rate_limit_per_minute
    key = "api:" + client_ip(request)
    now = time.monotonic()
    q = _hits[key]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many requests")
    q.append(now)


def auth_rate_limit(request: Request):
    """Stricter limit for login/register (brute force)."""
    now = time.monotonic()
    key = "auth:" + client_ip(request)
    q = _hits[key]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= 20:
        raise HTTPException(429, "Too many attempts, try again later")
    q.append(now)
