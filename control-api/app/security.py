"""SIM-less authentication helpers: scrypt password hashing, Ed25519 verification, and JWT."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Connection

from app.config import get_settings
from app.db import get_conn

_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Hash a password using stdlib scrypt (N=2**14, r=8, p=1)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    salt = base64.b64decode(parts[1])
    expected = base64.b64decode(parts[2])
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(derived, expected)


def normalize_ed25519_public_key(pub_key_b64: str) -> str:
    """Validate and canonicalize a base64-encoded raw 32-byte Ed25519 public key."""
    try:
        raw = base64.b64decode(pub_key_b64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid base64 Ed25519 public key") from exc
    if len(raw) != 32:
        raise HTTPException(status_code=400, detail="Ed25519 public key must be exactly 32 raw bytes")
    # Ensure key bytes construct a valid Ed25519 key
    Ed25519PublicKey.from_public_bytes(raw)
    return base64.b64encode(raw).decode("ascii")


def verify_ed25519_signature(pub_key_b64: str, message: str, signature_b64: str) -> bool:
    try:
        pub_raw = base64.b64decode(pub_key_b64, validate=True)
        sig_raw = base64.b64decode(signature_b64, validate=True)
        pub = Ed25519PublicKey.from_public_bytes(pub_raw)
        pub.verify(sig_raw, message.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError):
        return False


def create_access_token(subscriber: dict[str, Any]) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(subscriber["id"]),
        "account_code": subscriber["account_code"],
        "auth_method": subscriber["auth_method"],
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def get_current_subscriber(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    settings = get_settings()
    try:
        payload = jwt.decode(creds.credentials, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token") from exc

    sub_id = payload.get("sub")
    row = conn.execute(
        """
        SELECT id, account_code, display_name, email, sip_username, sip_realm,
               auth_method, ed25519_public_key, is_active, created_at
        FROM subscribers
        WHERE id = %s AND is_active = TRUE
        """,
        (sub_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Subscriber not found or inactive")
    return row
