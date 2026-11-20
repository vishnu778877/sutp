"""DB-aware Truckstop integration helpers: client factory, credentials, health, request logging."""
from datetime import timedelta
from typing import Callable
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ...config import get_settings
from ...db import SessionLocal
from ...models import TruckstopApiRequest, TruckstopIntegration, utcnow
from ...security import encrypt, mask
from .client import BASE_URLS, PasswordTokenProvider, TruckstopClient, TruckstopAuthError, TruckstopError
from .mock import MockTruckstopClient

_MOCKS: dict = {}
_client_override: Callable | None = None  # tests inject a client factory here


def set_client_factory(fn: Callable | None) -> None:
    global _client_override
    _client_override = fn


def get_integration(db: Session, org_id) -> TruckstopIntegration | None:
    return db.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == org_id))


def is_configured(integ: TruckstopIntegration | None) -> bool:
    if integ is None:
        return False
    if integ.environment == "mock":
        return get_settings().allow_mock_integrations
    return bool(integ.client_id_enc and integ.client_secret_enc and integ.username_enc and integ.password_enc)


def save_credentials(db: Session, org_id, *, environment: str, client_id: str | None, client_secret: str | None,
                     username: str | None, password: str | None, post_as_user_id: str | None) -> TruckstopIntegration:
    if environment not in ("integration", "production", "mock"):
        raise ValueError("environment must be integration, production or mock")
    if environment == "mock" and not get_settings().allow_mock_integrations:
        raise ValueError("Mock environment is disabled (ALLOW_MOCK_INTEGRATIONS=false).")
    integ = get_integration(db, org_id)
    if integ is None:
        integ = TruckstopIntegration(org_id=org_id, mapping_config={})
        db.add(integ)
    integ.environment = environment
    if client_id:
        integ.client_id_enc, integ.client_id_masked = encrypt(client_id), mask(client_id)
    if client_secret:
        integ.client_secret_enc = encrypt(client_secret)
    if username:
        integ.username_enc, integ.username_display = encrypt(username), username
    if password:
        integ.password_enc = encrypt(password)
    integ.post_as_user_id = post_as_user_id or None
    # new credentials invalidate cached tokens
    integ.access_token_enc = integ.refresh_token_enc = None
    integ.access_token_expires_at = None
    integ.auth_status = "UNKNOWN" if is_configured(integ) else "UNCONFIGURED"
    db.flush()
    return integ


def _log_request(org_id):
    def log(rec: dict):
        s = SessionLocal()  # independent session so the audit row survives caller rollbacks
        try:
            s.add(TruckstopApiRequest(org_id=org_id, load_id=rec.get("load_id"), operation=rec["operation"],
                                      method=rec["method"], path=rec["path"], http_status=rec.get("http_status"),
                                      duration_ms=rec.get("duration_ms"), request_body=rec.get("request_body"),
                                      response_body=rec.get("response_body"), correlation_id=rec.get("correlation_id"),
                                      error_message=rec.get("error_message")))
            integ = s.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == org_id))
            if integ:
                if rec.get("http_status") and rec["http_status"] < 400:
                    integ.last_success_at = utcnow()
                    integ.auth_status = "OK"
                elif rec.get("error_message"):
                    integ.last_failure_at = utcnow()
            s.commit()
        finally:
            s.close()
    return log


def get_client(db: Session, org_id):
    if _client_override is not None:
        return _client_override(org_id)
    integ = get_integration(db, org_id)
    if not is_configured(integ):
        raise TruckstopAuthError("Truckstop integration is not configured")
    if integ.environment == "mock":
        return _MOCKS.setdefault(org_id, MockTruckstopClient())
    base = BASE_URLS[integ.environment]
    return TruckstopClient(base, PasswordTokenProvider(org_id, SessionLocal, base), request_logger=_log_request(org_id))


def health(db: Session, org_id) -> dict:
    integ = get_integration(db, org_id)
    if not is_configured(integ):
        return {"health": "unconfigured", "auth_status": "UNCONFIGURED"}
    recent_fail = db.scalar(select(func.count()).select_from(TruckstopApiRequest).where(
        TruckstopApiRequest.org_id == org_id, TruckstopApiRequest.created_at > utcnow() - timedelta(hours=1),
        TruckstopApiRequest.error_message.is_not(None)))
    recent_ok = db.scalar(select(func.count()).select_from(TruckstopApiRequest).where(
        TruckstopApiRequest.org_id == org_id, TruckstopApiRequest.created_at > utcnow() - timedelta(hours=1),
        TruckstopApiRequest.error_message.is_(None)))
    h = "healthy"
    if integ.auth_status == "FAILED":
        h = "down"
    elif recent_fail and recent_fail >= max(3, recent_ok or 0):
        h = "degraded"
    return {"health": h, "auth_status": integ.auth_status}


def test_connection(db: Session, org_id) -> tuple[bool, str]:
    """Obtain a token and call the documented read-only searchfield endpoint. Never creates a load."""
    try:
        client = get_client(db, org_id)
        if getattr(client, "is_mock", False):
            return True, "Mock adapter active (nothing is sent to Truckstop)."
        client.search_fields()
        return True, "Authenticated and reached the Truckstop Load Management API."
    except TruckstopAuthError as e:
        return False, f"Authentication failed: {e}"
    except TruckstopError as e:
        return False, f"Truckstop API error: {e}"
