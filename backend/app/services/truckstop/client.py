"""Truckstop Load Management API client (official endpoints only).

Documented operations (developer.truckstop.com):
  POST   /auth/token?scope=truckstop            token (password / refresh_token grants), Basic clientID:secret
  POST   /loadmanagement/v2/load                create load  (201)
  GET    /loadmanagement/v2/load/{LoadGuid}     get load
  PUT    /loadmanagement/v2/load/{LoadGuid}     update load (must send ALL fields)
  DELETE /loadmanagement/v2/load/{LoadGuid}     delete (body: reason, comment) -> 204
  POST   /loadmanagement/v2/load/search         search posted loads
  GET    /loadmanagement/v2/load/searchfield    searchable fields
  POST   /loadmanagement/v2/load/refresh/integrator   body: [guid,...] -> 202
  POST   /loadmanagement/v2/load/boost          {loadId}   (broker accounts)
  PUT    /loadmanagement/v2/load/boost          {loadId, unboostedDate}
Base URLs: https://api-int.truckstop.com (stage), https://api.truckstop.com (production).
"""
import base64
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Protocol
import httpx

log = logging.getLogger(__name__)

BASE_URLS = {"integration": "https://api-int.truckstop.com", "production": "https://api.truckstop.com"}


class TruckstopError(Exception):
    def __init__(self, message: str, *, status: int | None = None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


class TruckstopAuthError(TruckstopError):
    """401/403 or token acquisition failure. The request was NOT processed."""


class TruckstopRejected(TruckstopError):
    """4xx other than auth/429: the payload was rejected; retrying the same payload will not help."""


class TruckstopRetryable(TruckstopError):
    """The request was definitely NOT processed (429, 503, connection refused). Safe to retry."""


class TruckstopUncertain(TruckstopError):
    """Outcome unknown (timeout, 500/502/504, dropped connection). MUST reconcile before any retry."""


class TruckstopNotSupported(TruckstopError):
    pass


@dataclass
class ApiResult:
    status: int
    body: dict | list | None
    headers: dict = field(default_factory=dict)
    correlation_id: str | None = None


class TokenProvider(Protocol):
    def get_access_token(self, *, force_refresh: bool = False) -> str: ...


RequestLogger = Callable[[dict], None]


class TruckstopClient:
    def __init__(self, base_url: str, tokens: TokenProvider, *, http: httpx.Client | None = None,
                 request_logger: RequestLogger | None = None, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.tokens = tokens
        self.http = http or httpx.Client(timeout=timeout)
        self.request_logger = request_logger

    # ---- low level ----
    def _request(self, operation: str, method: str, path: str, *, json=None, params=None, load_id=None,
                 retry_auth: bool = True) -> ApiResult:
        token = self.tokens.get_access_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "accept": "application/json"}
        started = time.monotonic()
        rec = {"operation": operation, "method": method, "path": path, "request_body": json, "load_id": load_id}
        try:
            resp = self.http.request(method, self.base_url + path, json=json, params=params, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            self._log(rec, None, None, started, f"connection error before send: {e}")
            raise TruckstopRetryable(f"connection error: {e}") from e
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError, httpx.ReadError) as e:
            self._log(rec, None, None, started, f"outcome unknown: {e}")
            raise TruckstopUncertain(f"request outcome unknown: {e}") from e
        body = None
        if resp.content:
            try:
                body = resp.json()
            except ValueError:
                body = {"raw": resp.text[:2000]}
        corr = resp.headers.get("CorrelationId") or resp.headers.get("correlationid")
        res = ApiResult(resp.status_code, body, dict(resp.headers), corr)
        err = None if resp.is_success else f"HTTP {resp.status_code}: {str(body)[:500]}"
        self._log(rec, resp.status_code, body, started, err, corr)
        s = resp.status_code
        if s == 401 and retry_auth:
            self.tokens.get_access_token(force_refresh=True)
            return self._request(operation, method, path, json=json, params=params, load_id=load_id, retry_auth=False)
        if resp.is_success:
            return res
        if s in (401, 403):
            raise TruckstopAuthError(f"authorization failed ({s})", status=s, body=body)
        if s == 429 or s == 503:
            raise TruckstopRetryable(f"HTTP {s}: temporarily unavailable/rate limited", status=s, body=body)
        if s >= 500:
            raise TruckstopUncertain(f"HTTP {s}: server error, outcome unknown", status=s, body=body)
        raise TruckstopRejected(f"HTTP {s}: {str(body)[:500]}", status=s, body=body)

    def _log(self, rec, status, body, started, error, corr=None):
        if self.request_logger:
            try:
                self.request_logger({**rec, "http_status": status, "response_body": body,
                                     "duration_ms": int((time.monotonic() - started) * 1000),
                                     "error_message": error, "correlation_id": corr})
            except Exception:  # logging must never break a request
                log.exception("request logger failed")

    # ---- operations ----
    def create_load(self, payload: dict, load_id=None) -> ApiResult:
        return self._request("create_load", "POST", "/loadmanagement/v2/load", json=payload, load_id=load_id)

    def get_load(self, guid: str) -> ApiResult:
        return self._request("get_load", "GET", f"/loadmanagement/v2/load/{guid}")

    def update_load(self, guid: str, body: dict) -> ApiResult:
        return self._request("update_load", "PUT", f"/loadmanagement/v2/load/{guid}", json=body)

    def delete_load(self, guid: str, reason: str, comment: str = "") -> ApiResult:
        return self._request("delete_load", "DELETE", f"/loadmanagement/v2/load/{guid}",
                             json={"reason": reason, "comment": comment})

    def search_loads(self, *, criteria: list[dict] | None = None, sort: list[dict] | None = None,
                     page: int = 1, page_size: int = 100) -> ApiResult:
        body: dict = {"pagination": {"pageNumber": page, "pageSize": page_size}}
        if criteria:
            body["searchCriteria"] = criteria
        if sort:
            body["sortCriteria"] = sort
        return self._request("search_loads", "POST", "/loadmanagement/v2/load/search", json=body)

    def search_fields(self) -> ApiResult:
        return self._request("search_fields", "GET", "/loadmanagement/v2/load/searchfield")

    def refresh_loads(self, guids: list[str]) -> ApiResult:
        return self._request("refresh_load", "POST", "/loadmanagement/v2/load/refresh/integrator", json=guids)

    def boost_load(self, guid: str) -> ApiResult:
        return self._request("boost_load", "POST", "/loadmanagement/v2/load/boost", json={"loadId": guid})

    def update_boost(self, guid: str, unboosted_at: datetime | None = None) -> ApiResult:
        ts = (unboosted_at or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self._request("update_boost", "PUT", "/loadmanagement/v2/load/boost",
                             json={"loadId": guid, "unboostedDate": ts})

    # ---- reconciliation after an uncertain create ----
    def find_load_by_number(self, load_number: str, *, pages: int = 3) -> dict | None:
        """Look for a posted load by our `loadNumber`. Uses the documented search endpoint; if a LoadNumber search field
        exists (per /searchfield) we filter server-side, otherwise we scan the most recent pages and compare locally."""
        criteria = None
        try:
            fields = self.search_fields().body or []
            for f in fields:
                if str(f.get("searchName", "")).lower() == "loadnumber" and "Eq" in (f.get("comparisonOperators") or []):
                    criteria = [{"name": f["searchName"], "operator": "Eq", "value": load_number}]
                    break
        except TruckstopError:
            raise
        for page in range(1, pages + 1):
            res = self.search_loads(criteria=criteria, sort=[{"name": "CreatedDateTime", "direction": "descending"}]
                                    if criteria is None else None, page=page, page_size=100)
            for item in (res.body or {}).get("data", []) or []:
                if str(item.get("loadNumber")) == load_number:
                    return item
            pg = (res.body or {}).get("pagination", {})
            if page >= (pg.get("totalPages") or 1):
                break
        return None


class PasswordTokenProvider:
    """Resource Owner token flow with refresh. Persists tokens encrypted. Serializes refreshes with a row lock because
    a refresh invalidates the previous token pair."""

    def __init__(self, org_id, session_factory, base_url: str, *, http: httpx.Client | None = None,
                 grant_param_name: str = "grant_Type"):
        self.org_id = org_id
        self.session_factory = session_factory
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=30)
        self.grant_param = grant_param_name

    def _token_request(self, creds: dict, form: dict) -> dict:
        basic = base64.b64encode(f"{creds['client_id']}:{creds['client_secret']}".encode()).decode()
        try:
            r = self.http.post(f"{self.base_url}/auth/token", params={"scope": "truckstop"}, data=form,
                               headers={"Authorization": f"Basic {basic}", "accept": "application/json",
                                        "Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError as e:
            raise TruckstopRetryable(f"token endpoint unreachable: {e}") from e
        if r.status_code >= 500:
            raise TruckstopRetryable(f"token endpoint HTTP {r.status_code}", status=r.status_code)
        if r.status_code != 200:
            raise TruckstopAuthError(f"token request rejected (HTTP {r.status_code})", status=r.status_code)
        data = r.json()
        if "access_token" not in data:
            raise TruckstopAuthError("token response missing access_token")
        return data

    def get_access_token(self, *, force_refresh: bool = False) -> str:
        from ...models import TruckstopIntegration, utcnow
        from ...security import decrypt, encrypt
        from sqlalchemy import select
        s = self.session_factory()
        try:
            row = s.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == self.org_id).with_for_update())
            if row is None or not row.client_id_enc:
                raise TruckstopAuthError("Truckstop credentials are not configured")
            now = utcnow()
            if (not force_refresh and row.access_token_enc and row.access_token_expires_at
                    and row.access_token_expires_at - now > timedelta(seconds=90)):
                return decrypt(row.access_token_enc)
            creds = {"client_id": decrypt(row.client_id_enc), "client_secret": decrypt(row.client_secret_enc)}
            data = None
            if row.refresh_token_enc:
                try:
                    data = self._token_request(creds, {self.grant_param: "refresh_token",
                                                       "refresh_token": decrypt(row.refresh_token_enc)})
                except TruckstopAuthError:
                    data = None  # fall back to password grant
            try:
                if data is None:
                    data = self._token_request(creds, {self.grant_param: "password", "username": decrypt(row.username_enc),
                                                       "password": decrypt(row.password_enc)})
            except TruckstopAuthError:
                row.auth_status = "FAILED"
                row.last_failure_at = utcnow()
                s.commit()
                raise
            row.access_token_enc = encrypt(data["access_token"])
            if data.get("refresh_token"):
                row.refresh_token_enc = encrypt(data["refresh_token"])
            row.access_token_expires_at = now + timedelta(seconds=int(data.get("expires_in", 1100)))
            row.auth_status = "OK"
            s.commit()
            return data["access_token"]
        finally:
            s.close()
