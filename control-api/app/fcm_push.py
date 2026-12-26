"""Optional free Firebase Spark FCM HTTP v1 data-only push wake-up client.

Zero new dependencies: uses already-installed PyJWT, cryptography, and httpx.
Preserves 100% offline/LAN operation whenever PUSH_PROVIDER != "fcm".
Never logs private keys, OAuth access tokens, or full FCM device tokens.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any, Callable

import httpx
import jwt
from psycopg import Connection

from app.config import get_settings

logger = logging.getLogger(__name__)

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_TIMEOUT_SEC = 3.0

PushSenderFn = Callable[[str, dict[str, str], int], tuple[str, str]]
_custom_sender: PushSenderFn | None = None
_cached_client: FcmHttpV1Client | None = None
_cached_client_path: str = ""


def set_custom_sender(sender: PushSenderFn | None) -> None:
    """Inject a mock sender for unit tests (never contacts Google)."""
    global _custom_sender
    _custom_sender = sender


def reset_custom_sender() -> None:
    global _custom_sender
    _custom_sender = None


class FcmHttpV1Client:
    """Minimal FCM HTTP v1 client using a local Firebase Admin SDK service account JSON."""

    def __init__(self, service_account_path: str, timeout_sec: float = DEFAULT_TIMEOUT_SEC) -> None:
        self._path = service_account_path
        self._timeout = timeout_sec
        self._sa: dict[str, Any] = json.loads(Path(service_account_path).read_text(encoding="utf-8"))
        self._project_id = str(self._sa["project_id"])
        self._client_email = str(self._sa["client_email"])
        self._private_key = str(self._sa["private_key"])
        self._token_uri = str(self._sa.get("token_uri") or DEFAULT_TOKEN_URI)
        self._access_token: str | None = None
        self._access_token_exp: float = 0.0

    def _get_access_token(self) -> str:
        now = time.time()
        if self._access_token and now < (self._access_token_exp - 120.0):
            return self._access_token

        iat = int(now)
        exp = iat + 3600
        assertion = jwt.encode(
            {
                "iss": self._client_email,
                "scope": FCM_SCOPE,
                "aud": self._token_uri,
                "iat": iat,
                "exp": exp,
            },
            self._private_key,
            algorithm="RS256",
        )
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(
                self._token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            resp.raise_for_status()
            payload = resp.json()
        self._access_token = str(payload["access_token"])
        self._access_token_exp = now + float(payload.get("expires_in", 3600))
        return self._access_token

    def send_data_message(
        self,
        fcm_token: str,
        data: dict[str, str],
        ttl_seconds: int = 25,
    ) -> tuple[str, str]:
        """Send a HIGH-priority data-only FCM message (no notification block)."""
        ttl_clamped = max(5, min(60, int(ttl_seconds)))
        body = {
            "message": {
                "token": fcm_token,
                "data": data,
                "android": {
                    "priority": "HIGH",
                    "ttl": f"{ttl_clamped}s",
                },
            }
        }
        try:
            access_token = self._get_access_token()
            url = f"https://fcm.googleapis.com/v1/projects/{self._project_id}/messages:send"
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {access_token}"},
                    json=body,
                )
        except httpx.TimeoutException:
            return "error", "fcm_timeout"
        except (httpx.HTTPError, OSError, KeyError, ValueError) as exc:
            return "error", f"fcm_error:{type(exc).__name__}"

        if 200 <= resp.status_code < 300:
            return "sent", "ok"

        err_text = ""
        try:
            err_json = resp.json()
            err_info = err_json.get("error") or {}
            status_str = str(err_info.get("status") or "")
            details = err_info.get("details") or []
            error_codes = [str(d.get("errorCode") or "") for d in details if isinstance(d, dict)]
            err_text = " ".join([status_str, *error_codes]).upper()
        except ValueError:
            err_text = ""

        if resp.status_code == 404 or any(
            code in err_text for code in ("UNREGISTERED", "SENDER_ID_MISMATCH")
        ):
            return "unregistered", f"http_{resp.status_code}_unregistered"
        if resp.status_code == 400 and "INVALID_ARGUMENT" in err_text:
            return "unregistered", "http_400_invalid_token"
        return "error", f"http_{resp.status_code}"


def _get_fcm_client() -> FcmHttpV1Client | None:
    global _cached_client, _cached_client_path
    settings = get_settings()
    sa_path = settings.firebase_service_account_path
    if not sa_path or not Path(sa_path).is_file():
        return None
    if _cached_client is None or _cached_client_path != sa_path:
        try:
            _cached_client = FcmHttpV1Client(sa_path)
            _cached_client_path = sa_path
        except Exception as exc:
            logger.warning("Failed to initialize FCM client: %s", type(exc).__name__)
            return None
    return _cached_client


def dispatch_incoming_call_push(
    conn: Connection,
    callee_account: str,
    call_id: str,
    caller_cli: str,
    ttl_seconds: int = 25,
    sender: PushSenderFn | None = None,
) -> dict[str, Any]:
    """Send high-priority data-only INCOMING_CALL push to active devices for callee_account."""
    settings = get_settings()
    if settings.push_provider != "fcm":
        return {
            "dispatched": False,
            "provider": settings.push_provider,
            "sent": 0,
            "failed": 0,
            "deactivated": 0,
            "latency_ms": 0,
        }

    t0 = time.monotonic()
    tokens = conn.execute(
        """
        SELECT id, device_id, fcm_token
        FROM device_push_tokens
        WHERE account = %s AND active = TRUE
        ORDER BY updated_at DESC
        """,
        (callee_account,),
    ).fetchall()

    if not tokens:
        return {
            "dispatched": False,
            "provider": "fcm",
            "sent": 0,
            "failed": 0,
            "deactivated": 0,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }

    active_sender = sender or _custom_sender
    if active_sender is None:
        client = _get_fcm_client()
        if client is None:
            return {
                "dispatched": False,
                "provider": "fcm",
                "sent": 0,
                "failed": len(tokens),
                "deactivated": 0,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "reason": "fcm_not_configured",
            }
        active_sender = client.send_data_message

    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=max(5, min(60, int(ttl_seconds))))
    ).isoformat().replace("+00:00", "Z")
    data_payload = {
        "type": "INCOMING_CALL",
        "call_id": call_id,
        "caller_cli": caller_cli,
        "callee_account": callee_account,
        "expires_at": expires_at,
    }

    sent = 0
    failed = 0
    deactivated = 0
    for row in tokens:
        try:
            outcome, _detail = active_sender(str(row["fcm_token"]), data_payload, ttl_seconds)
        except Exception:
            outcome = "error"

        if outcome == "sent":
            sent += 1
        elif outcome == "unregistered":
            conn.execute(
                "UPDATE device_push_tokens SET active = FALSE, updated_at = NOW() WHERE id = %s",
                (row["id"],),
            )
            deactivated += 1
        else:
            failed += 1

    latency_ms = int((time.monotonic() - t0) * 1000)
    return {
        "dispatched": sent > 0,
        "provider": "fcm",
        "sent": sent,
        "failed": failed,
        "deactivated": deactivated,
        "latency_ms": latency_ms,
    }
