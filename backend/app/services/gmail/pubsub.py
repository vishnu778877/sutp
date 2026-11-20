"""Verification of Google Pub/Sub push requests (OIDC JWT signed by Google)."""
import base64
import json
import jwt
from fastapi import HTTPException

JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_jwk_client = None


def verify_push(auth_header: str, audience: str, service_account: str) -> dict:
    global _jwk_client
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(401, "missing token")
    token = auth_header.split(" ", 1)[1]
    try:
        _jwk_client = _jwk_client or jwt.PyJWKClient(JWKS_URL)
        key = _jwk_client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=audience,
                            issuer=["https://accounts.google.com", "accounts.google.com"])
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid push token")
    if service_account and claims.get("email") != service_account:
        raise HTTPException(403, "unexpected push service account")
    return claims


def parse_push(body: dict) -> tuple[str, str | None]:
    data = (body.get("message") or {}).get("data", "")
    try:
        payload = json.loads(base64.b64decode(data + "=" * (-len(data) % 4)))
    except Exception:
        raise HTTPException(400, "bad pubsub payload")
    return payload.get("emailAddress", ""), str(payload.get("historyId")) if payload.get("historyId") else None
