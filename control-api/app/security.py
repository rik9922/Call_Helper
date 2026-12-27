"""SIM-less authentication helpers: scrypt password hashing, Ed25519 verification, JWT, internal token, and rate limiters."""

from __future__ import annotations

import base64
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from psycopg import Connection
try:
    import redis as redis_lib
except ImportError:  # pragma: no cover
    redis_lib = None

from app.config import get_settings
from app.db import get_conn

_bearer = HTTPBearer(auto_error=False)

_redis_client: Any = None
_redis_url_cached: str | None = None

_LUA_SLIDING_CHECK = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local max_hits = tonumber(ARGV[3])
local member = ARGV[4]
local record = tonumber(ARGV[5])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= max_hits then
  return 0
end
if record == 1 then
  redis.call('ZADD', key, now, member)
  redis.call('EXPIRE', key, math.ceil(window) + 5)
end
return 1
"""


def get_redis_client() -> Any:
    """Return a shared Redis client when REDIS_URL is configured and reachable, else None."""
    global _redis_client, _redis_url_cached
    url = get_settings().redis_url
    if not url or redis_lib is None:
        return None
    if _redis_client is not None and _redis_url_cached == url:
        return _redis_client
    try:
        client = redis_lib.Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        client.ping()
        _redis_client = client
        _redis_url_cached = url
        return _redis_client
    except Exception:
        _redis_client = None
        _redis_url_cached = None
        return None


def reset_redis_client_cache() -> None:
    global _redis_client, _redis_url_cached
    _redis_client = None
    _redis_url_cached = None


class AuthFailureRateLimiter:
    """Sliding-window failure limiter backed by Redis when configured (multi-worker safe)."""

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: int = 60,
        detail: str = "Too many failed login attempts. Try again later.",
        namespace: str = "auth_fail",
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.detail = detail
        self.namespace = namespace
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _rkey(self, key: str) -> str:
        return f"ch:rl:{self.namespace}:{key}"

    def _prune(self, dq: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while dq and dq[0] < cutoff:
            dq.popleft()

    def check(self, key: str) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                now = time.time()
                ok = rc.eval(_LUA_SLIDING_CHECK, 1, self._rkey(key), now, self.window_seconds, self.max_failures, "chk", 0)
                if int(ok) == 0:
                    raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=self.detail)
                return
            except HTTPException:
                raise
            except Exception:
                pass
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            self._prune(dq, now)
            if len(dq) >= self.max_failures:
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=self.detail)

    def record_failure(self, key: str) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                now = time.time()
                member = f"{now:.6f}:{secrets.token_hex(4)}"
                rc.eval(_LUA_SLIDING_CHECK, 1, self._rkey(key), now, self.window_seconds, self.max_failures + 1000, member, 1)
                return
            except Exception:
                pass
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            self._prune(dq, now)
            dq.append(now)

    def clear(self, key: str) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                rc.delete(self._rkey(key))
            except Exception:
                pass
        with self._lock:
            self._hits.pop(key, None)

    def reset(self) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                keys = list(rc.scan_iter(match=f"ch:rl:{self.namespace}:*"))
                if keys:
                    rc.delete(*keys)
            except Exception:
                pass
        with self._lock:
            self._hits.clear()


class RequestRateLimiter:
    """Sliding-window request limiter backed by Redis when configured (multi-worker safe)."""

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: int = 60,
        detail: str = "Too many requests. Try again later.",
        namespace: str = "req",
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.detail = detail
        self.namespace = namespace
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _rkey(self, key: str) -> str:
        return f"ch:rl:{self.namespace}:{key}"

    def check(self, key: str) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                now = time.time()
                member = f"{now:.6f}:{secrets.token_hex(4)}"
                ok = rc.eval(_LUA_SLIDING_CHECK, 1, self._rkey(key), now, self.window_seconds, self.max_requests, member, 1)
                if int(ok) == 0:
                    raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=self.detail)
                return
            except HTTPException:
                raise
            except Exception:
                pass
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=self.detail)
            dq.append(now)

    def reset(self) -> None:
        rc = get_redis_client()
        if rc is not None:
            try:
                keys = list(rc.scan_iter(match=f"ch:rl:{self.namespace}:*"))
                if keys:
                    rc.delete(*keys)
            except Exception:
                pass
        with self._lock:
            self._hits.clear()


login_failure_limiter = AuthFailureRateLimiter(max_failures=5, window_seconds=60, namespace="login_fail")
ip_auth_burst_limiter = AuthFailureRateLimiter(
    max_failures=30,
    window_seconds=60,
    detail="Too many failed authentication attempts from this IP. Try again later.",
    namespace="ip_burst",
)
auth_ip_limiter = RequestRateLimiter(max_requests=30, window_seconds=60, namespace="auth_ip")


def compute_sip_md5_cred(username: str, realm: str, password: str) -> str:
    """Compute Asterisk PJSIP RFC 3261 HA1 digest: MD5(username:realm:password).

    NOTE (M1): HA1 is inherently a password-equivalent credential under RFC 3261 HTTP Digest
    (pass-the-hash). Risk is mitigated by mandatory TLS/WSS transport, non-public Postgres,
    and per-user derived SIP secrets isolated from JWT_SECRET.
    """
    return hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()


def derive_sip_password(identifier: str, context: str) -> str:
    """Deterministically derive a 24-char URL-safe SIP password via HMAC-SHA256.

    Uses dedicated SIP_DERIVATION_KEY + SIP_KEY_VERSION (completely separated from JWT_SECRET
    so rotating/leaking JWT signing keys never compromises or breaks dynamic/guest SIP creds).
    """
    settings = get_settings()
    key = settings.sip_derivation_key
    if not key:
        raise RuntimeError("SIP_DERIVATION_KEY must be configured")
    msg = f"sip-cred:v{settings.sip_key_version}:{identifier}:{context}".encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:24]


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


def require_internal_token(request: Request) -> None:
    """Verify X-Internal-Token header using constant-time hmac.compare_digest."""
    settings = get_settings()
    expected = settings.internal_api_token
    provided = request.headers.get("x-internal-token", "")
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid internal API token",
        )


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
               auth_method, ed25519_public_key, fallback_pstn_number, is_active, created_at
        FROM subscribers
        WHERE id = %s AND is_active = TRUE
        """,
        (sub_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Subscriber not found or inactive")
    return row


def require_user_or_internal(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any] | None:
    """Accept either a valid User JWT or a valid X-Internal-Token (never unauthenticated)."""
    settings = get_settings()
    provided = request.headers.get("x-internal-token", "")
    if settings.internal_api_token and provided and hmac.compare_digest(provided, settings.internal_api_token):
        return None
    return get_current_subscriber(creds, conn)
