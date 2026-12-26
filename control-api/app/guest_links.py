"""Phase 7 — Ephemeral 1-Tap Guest WebRTC Call Links & PJSIP Realtime Lifecycle."""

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

from fastapi import HTTPException
from psycopg import Connection

from app.config import get_settings
from app.security import compute_sip_md5_cred, derive_sip_password


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding-window rate limiter for unauthenticated guest endpoints."""

    def __init__(self, max_requests: int = 30, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, client_key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits[client_key]
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests for guest call links. Please wait and retry.",
                )
            dq.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


guest_rate_limiter = SlidingWindowRateLimiter(max_requests=60, window_seconds=60)


def _delete_realtime_guest(conn: Connection, guest_sip_user: str) -> None:
    """Purge temporary guest_* credentials from Asterisk 22 PJSIP Realtime tables."""
    if not guest_sip_user.startswith("guest_"):
        return
    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (guest_sip_user,))
    conn.execute("DELETE FROM ps_auths WHERE id = %s", (guest_sip_user,))
    conn.execute("DELETE FROM ps_aors WHERE id = %s", (guest_sip_user,))


def cleanup_expired_guest_links(conn: Connection) -> list[str]:
    """Expire overdue PENDING/ACTIVE guest links and remove their PJSIP Realtime rows."""
    expired = conn.execute(
        """
        UPDATE guest_call_links
        SET status = 'EXPIRED',
            completed_at = COALESCE(completed_at, NOW())
        WHERE status IN ('PENDING', 'ACTIVE')
          AND expires_at <= NOW()
        RETURNING token, guest_sip_user
        """
    ).fetchall()
    cleaned_users: list[str] = []
    for row in expired:
        _delete_realtime_guest(conn, row["guest_sip_user"])
        cleaned_users.append(row["guest_sip_user"])
    return cleaned_users


def complete_guest_link(
    conn: Connection,
    *,
    token: str | None = None,
    guest_sip_user: str | None = None,
    call_id: str | None = None,
) -> dict[str, Any] | None:
    """Mark a guest call link COMPLETED and delete its ephemeral PJSIP Realtime account."""
    if token:
        row = conn.execute(
            """
            UPDATE guest_call_links
            SET status = CASE WHEN status IN ('PENDING', 'ACTIVE') THEN 'COMPLETED' ELSE status END,
                completed_at = COALESCE(completed_at, NOW()),
                call_id = COALESCE(%s, call_id)
            WHERE token = %s
            RETURNING token, creator_account, caller_cli, guest_sip_user, status, call_id, expires_at, completed_at
            """,
            (call_id, token),
        ).fetchone()
    elif guest_sip_user:
        row = conn.execute(
            """
            UPDATE guest_call_links
            SET status = CASE WHEN status IN ('PENDING', 'ACTIVE') THEN 'COMPLETED' ELSE status END,
                completed_at = COALESCE(completed_at, NOW()),
                call_id = COALESCE(%s, call_id)
            WHERE guest_sip_user = %s
            RETURNING token, creator_account, caller_cli, guest_sip_user, status, call_id, expires_at, completed_at
            """,
            (call_id, guest_sip_user),
        ).fetchone()
    else:
        return None

    if row:
        _delete_realtime_guest(conn, row["guest_sip_user"])
    return row


def _build_guest_sip_credentials(
    guest_sip_user: str,
    sip_password: str,
    sip_realm: str,
    host: str,
) -> dict[str, Any]:
    settings = get_settings()
    ws_host = (host or "localhost").split(":")[0].strip() or "localhost"
    ice_host = (
        settings.external_media_ip
        if ws_host in ("localhost", "127.0.0.1") and settings.external_media_ip not in ("", "127.0.0.1")
        else ws_host
    )
    turn_username = f"{int(time.time()) + 600}:{guest_sip_user}"
    turn_credential = ""
    if settings.turn_auth_secret:
        digest = hmac.new(
            settings.turn_auth_secret.encode("utf-8"),
            turn_username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
        turn_credential = base64.b64encode(digest).decode("ascii")

    return {
        "sip_username": guest_sip_user,
        "sip_password": sip_password,
        "sip_domain": sip_realm,
        "sip_uri": f"sip:{guest_sip_user}@{sip_realm}",
        "wss_url": f"wss://{ws_host}:{settings.asterisk_wss_port}/ws",
        "ice_servers": [
            {"urls": f"stun:{ice_host}:3478"},
            *(
                [
                    {
                        "urls": f"turn:{ice_host}:3478?transport=udp",
                        "username": turn_username,
                        "credential": turn_credential,
                    },
                    {
                        "urls": f"turn:{ice_host}:3478?transport=tcp",
                        "username": turn_username,
                        "credential": turn_credential,
                    },
                ]
                if turn_credential
                else []
            ),
        ],
    }


def create_guest_link(
    conn: Connection,
    subscriber: dict[str, Any],
    caller_cli: str,
    host: str,
    ttl_seconds: int = 600,
) -> dict[str, Any]:
    """Create a 10-min single-use guest link and provision ephemeral PJSIP Realtime rows."""
    settings = get_settings()
    cleanup_expired_guest_links(conn)

    token = secrets.token_urlsafe(16)  # 128-bit URL-safe random token
    short_id = secrets.token_hex(4)
    guest_sip_user = f"guest_{short_id}"
    guest_password = derive_sip_password(guest_sip_user, f"{settings.sip_domain}:{token}")
    guest_md5_cred = compute_sip_md5_cred(guest_sip_user, settings.sip_domain, guest_password)
    clamped_ttl = max(30, min(ttl_seconds, 600))
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=clamped_ttl)
    clean_host = (host or "localhost").split(":")[0].strip() or "localhost"

    # Provision temporary PJSIP Realtime endpoint isolated in `from-guest` context
    # (restricted by sub-smart-route strictly to calling `creator_account` only — zero toll fraud)
    conn.execute(
        """
        INSERT INTO ps_aors (id, max_contacts, remove_existing, qualify_frequency, support_path)
        VALUES (%s, 1, 'yes', 30, 'yes')
        """,
        (guest_sip_user,),
    )
    conn.execute(
        """
        INSERT INTO ps_auths (id, auth_type, password, md5_cred, username, realm)
        VALUES (%s, 'md5', NULL, %s, %s, %s)
        """,
        (guest_sip_user, guest_md5_cred, guest_sip_user, settings.sip_domain),
    )
    conn.execute(
        """
        INSERT INTO ps_endpoints (
            id, aors, auth, context, disallow, allow,
            direct_media, rtp_symmetric, force_rport, rewrite_contact,
            webrtc, dtls_auto_generate_cert, trust_id_inbound, send_pai,
            callerid, max_audio_streams, max_video_streams,
            rtp_timeout, rtp_timeout_hold, timers, timers_min_se, timers_sess_expires
        )
        VALUES (
            %s, %s, %s, 'from-guest', 'all', 'opus,ulaw,alaw',
            'no', 'yes', 'yes', 'yes',
            'yes', 'yes', 'yes', 'yes',
            %s, 1, 0,
            30, 300, 'yes', 90, 1800
        )
        """,
        (guest_sip_user, guest_sip_user, guest_sip_user, f"Web Guest <{guest_sip_user}>"),
    )

    row = conn.execute(
        """
        INSERT INTO guest_call_links (
            token, creator_account, caller_cli, guest_sip_user, status, expires_at
        )
        VALUES (%s, %s, %s, %s, 'PENDING', %s)
        RETURNING token, creator_account, caller_cli, guest_sip_user, status, expires_at, created_at
        """,
        (token, subscriber["account_code"], caller_cli, guest_sip_user, expires_at),
    ).fetchone()

    return {
        "token": row["token"],
        "url": f"https://{clean_host}:3000/c/{row['token']}",
        "creator_account": row["creator_account"],
        "caller_cli": row["caller_cli"],
        "guest_sip_user": row["guest_sip_user"],
        "status": row["status"],
        "ttl_seconds": clamped_ttl,
        "expires_at": row["expires_at"].isoformat(),
        "created_at": row["created_at"].isoformat(),
    }


def get_guest_link_public(conn: Connection, token: str) -> dict[str, Any]:
    """Return unauthenticated link metadata, or HTTP 410 Gone if expired/completed."""
    cleanup_expired_guest_links(conn)
    row = conn.execute(
        """
        SELECT g.token, g.creator_account, g.caller_cli, g.guest_sip_user,
               g.status, g.expires_at, g.created_at, g.answered_at,
               s.display_name AS creator_display_name
        FROM guest_call_links g
        LEFT JOIN subscribers s ON s.account_code = g.creator_account
        WHERE g.token = %s
        LIMIT 1
        """,
        (token,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Guest call link not found")
    if row["status"] in ("EXPIRED", "COMPLETED"):
        raise HTTPException(status_code=410, detail="This one-time call link has expired.")
    return {
        "token": row["token"],
        "creator_account": row["creator_account"],
        "creator_display_name": row["creator_display_name"] or row["creator_account"],
        "caller_cli": row["caller_cli"],
        "status": row["status"],
        "expires_at": row["expires_at"].isoformat(),
        "created_at": row["created_at"].isoformat(),
        "answered_at": row["answered_at"].isoformat() if row["answered_at"] else None,
    }


def accept_guest_link(conn: Connection, token: str, host: str) -> dict[str, Any]:
    """Claim a PENDING single-use guest link, mark ACTIVE, and issue ephemeral SIP/WSS creds."""
    cleanup_expired_guest_links(conn)
    row = conn.execute(
        """
        SELECT g.token, g.creator_account, g.caller_cli, g.guest_sip_user,
               g.status, g.expires_at,
               s.display_name AS creator_display_name
        FROM guest_call_links g
        LEFT JOIN subscribers s ON s.account_code = g.creator_account
        WHERE g.token = %s
        FOR UPDATE OF g
        """,
        (token,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Guest call link not found")
    if row["status"] in ("EXPIRED", "COMPLETED"):
        raise HTTPException(status_code=410, detail="This one-time call link has expired.")
    if row["status"] == "ACTIVE":
        raise HTTPException(status_code=410, detail="This one-time call link has already been used.")

    auth_row = conn.execute(
        "SELECT realm, md5_cred FROM ps_auths WHERE id = %s",
        (row["guest_sip_user"],),
    ).fetchone()
    if auth_row is None or not auth_row["md5_cred"]:
        conn.execute(
            "UPDATE guest_call_links SET status = 'EXPIRED', completed_at = NOW() WHERE token = %s",
            (token,),
        )
        raise HTTPException(status_code=410, detail="This one-time call link has expired.")

    conn.execute(
        "UPDATE guest_call_links SET status = 'ACTIVE', answered_at = NOW() WHERE token = %s",
        (token,),
    )
    settings = get_settings()
    realm = auth_row["realm"] or settings.sip_domain
    guest_password = derive_sip_password(row["guest_sip_user"], f"{realm}:{token}")
    creds = _build_guest_sip_credentials(
        row["guest_sip_user"],
        guest_password,
        realm,
        host,
    )
    return {
        "token": row["token"],
        "status": "ACTIVE",
        "target_account": row["creator_account"],
        "creator_display_name": row["creator_display_name"] or row["creator_account"],
        "caller_cli": row["caller_cli"],
        "expires_at": row["expires_at"].isoformat(),
        **creds,
    }
