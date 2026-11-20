"""Which Google OAuth web client an organization uses: the one saved in the UI, else the server's env vars."""
from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.orm import Session
from ...config import get_settings
from ...models import GoogleOAuthSetting
from ...security import decrypt

CALLBACK_PATH = "/api/gmail/oauth/callback"


@dataclass(frozen=True)
class OAuthCreds:
    client_id: str
    client_secret: str
    redirect_uri: str
    source: str  # "ui" | "env"


def suggested_redirect_uri() -> str:
    return get_settings().frontend_url.rstrip("/") + CALLBACK_PATH


def env_creds() -> OAuthCreds | None:
    s = get_settings()
    if s.google_client_id and s.google_client_secret:
        return OAuthCreds(s.google_client_id, s.google_client_secret, s.google_redirect_uri or suggested_redirect_uri(), "env")
    return None


def get_creds(db: Session, org_id) -> OAuthCreds | None:
    row = db.scalar(select(GoogleOAuthSetting).where(GoogleOAuthSetting.org_id == org_id))
    if row is not None:
        return OAuthCreds(row.client_id, decrypt(row.client_secret_enc), row.redirect_uri or suggested_redirect_uri(), "ui")
    return env_creds()
