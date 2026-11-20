import base64
import hashlib
import time
import uuid
import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken
from .config import get_settings


def _fernet() -> Fernet:
    s = get_settings()
    key = s.master_key
    if not key:
        if s.environment == "production":
            raise RuntimeError("MASTER_KEY must be set in production")
        # deterministic dev key (never used in production)
        key = base64.urlsafe_b64encode(hashlib.sha256(b"automate-dev-key").digest()).decode()
    return Fernet(key.encode())


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as e:  # pragma: no cover
        raise ValueError("cannot decrypt secret (wrong MASTER_KEY?)") from e


def mask(secret: str | None) -> str | None:
    if not secret:
        return None
    return ("*" * 8) + secret[-4:] if len(secret) > 4 else "*" * 8


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode()[:72], bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode()[:72], hashed.encode())
    except ValueError:
        return False


def create_token(user_id, org_id, session_id) -> str:
    s = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"sub": str(user_id), "org": str(org_id), "sid": str(session_id), "iat": now, "exp": now + s.jwt_ttl_minutes * 60},
        s.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> dict:
    return jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])


def signed_state(payload: dict, ttl: int = 600) -> str:
    now = int(time.time())
    return jwt.encode({**payload, "nonce": uuid.uuid4().hex, "exp": now + ttl}, get_settings().jwt_secret, algorithm="HS256")


def read_state(state: str) -> dict:
    return jwt.decode(state, get_settings().jwt_secret, algorithms=["HS256"])
