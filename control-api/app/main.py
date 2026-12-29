"""Call_Helper Phase 2 — SIM-less Control Plane & Private ENUM Smart Router API."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import secrets
import time
from typing import Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from psycopg import Connection, errors as pg_errors
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db import close_pool, get_conn, init_pool
from app.fcm_push import dispatch_incoming_call_push
from app.guest_links import (
    accept_guest_link,
    cleanup_expired_guest_links,
    complete_guest_link,
    create_guest_link,
    get_guest_link_public,
    guest_rate_limiter,
)
from app.numbering import (
    normalize_number,
    reclaim_idle_numbers,
    sync_enum_for_local_number,
)
from app.router_logic import (
    complete_cdr,
    get_daily_real_pstn_used_seconds,
    get_pstn_allowlist,
    reap_stale_routed_cdrs,
    record_failover,
    resolve_route,
)
from app.security import (
    auth_ip_limiter,
    compute_sip_md5_cred,
    create_access_token,
    derive_sip_password,
    get_current_subscriber,
    hash_password,
    ip_auth_burst_limiter,
    login_failure_limiter,
    normalize_ed25519_public_key,
    require_internal_token,
    require_user_or_internal,
    verify_ed25519_signature,
    verify_password,
)
from app.ari_continuity import ari_orchestrator
from app.path_fsm import PathCandidate, fsm_registry, insert_path_transition
from app.signaling_ws import router as signaling_router


def _provision_pjsip_realtime(
    conn: Connection,
    account_code: str,
    display_name: str,
    sip_password: str,
    sip_domain: str,
    caller_cli: str | None = None,
) -> None:
    """Upsert Asterisk 22 PJSIP Realtime rows (ps_aors, ps_auths, ps_endpoints)."""
    cid_num = caller_cli or account_code
    conn.execute(
        """
        INSERT INTO ps_aors (id, max_contacts, remove_existing, remove_unavailable, qualify_frequency, support_path, outbound_proxy)
        VALUES (%s, 5, 'yes', 'yes', 30, 'yes', 'sip:172.28.0.20:5060^3Blr^3Bhide')
        ON CONFLICT (id) DO UPDATE
            SET remove_unavailable = 'yes',
                outbound_proxy = EXCLUDED.outbound_proxy
        """,
        (account_code,),
    )
    md5_cred = compute_sip_md5_cred(account_code, sip_domain, sip_password)
    conn.execute(
        """
        INSERT INTO ps_auths (id, auth_type, password, md5_cred, username, realm)
        VALUES (%s, 'md5', NULL, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE
            SET auth_type = 'md5',
                password = NULL,
                md5_cred = EXCLUDED.md5_cred,
                username = EXCLUDED.username,
                realm = EXCLUDED.realm
        """,
        (account_code, md5_cred, account_code, sip_domain),
    )
    conn.execute(
        """
        INSERT INTO ps_endpoints (
            id, aors, auth, context, disallow, allow,
            direct_media, rtp_symmetric, force_rport, rewrite_contact,
            transport, outbound_proxy,
            webrtc, dtls_auto_generate_cert, trust_id_inbound, send_pai,
            callerid, max_audio_streams, max_video_streams,
            rtp_timeout, rtp_timeout_hold, timers, timers_min_se, timers_sess_expires
        )
        VALUES (
            %s, %s, %s, 'from-internal', 'all', 'opus,ulaw,alaw',
            'no', 'yes', 'yes', 'no',
            'transport-udp', NULL,
            'yes', 'yes', 'yes', 'yes',
            %s, 1, 0,
            30, 300, 'yes', 90, 1800
        )
        ON CONFLICT (id) DO UPDATE
            SET rewrite_contact = 'no',
                transport = 'transport-udp',
                outbound_proxy = NULL,
                rtp_timeout = COALESCE(ps_endpoints.rtp_timeout, EXCLUDED.rtp_timeout),
                rtp_timeout_hold = COALESCE(ps_endpoints.rtp_timeout_hold, EXCLUDED.rtp_timeout_hold),
                timers = COALESCE(ps_endpoints.timers, EXCLUDED.timers),
                timers_min_se = COALESCE(ps_endpoints.timers_min_se, EXCLUDED.timers_min_se),
                timers_sess_expires = COALESCE(ps_endpoints.timers_sess_expires, EXCLUDED.timers_sess_expires)
        """,
        (account_code, account_code, account_code, f"{display_name} <{cid_num}>"),
    )


def _seed_lab_passwords() -> None:
    """Seed password_hash and PJSIP Realtime rows for lab accounts (1001-1003) from env vars."""
    settings = get_settings()
    if not settings.sip_seed_passwords:
        return
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            for acct, secret in settings.sip_seed_passwords.items():
                row = conn.execute(
                    "SELECT id, display_name, password_hash FROM subscribers WHERE account_code = %s",
                    (acct,),
                ).fetchone()
                if row:
                    if not row["password_hash"]:
                        conn.execute(
                            "UPDATE subscribers SET password_hash = %s WHERE id = %s",
                            (hash_password(secret), row["id"]),
                        )
                    cli_row = conn.execute(
                        "SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s AND is_default_cli = TRUE LIMIT 1",
                        (row["id"],),
                    ).fetchone()
                    _provision_pjsip_realtime(
                        conn,
                        acct,
                        row["display_name"],
                        secret,
                        settings.sip_domain,
                        cli_row["number_e164"] if cli_row else acct,
                    )


async def _guest_reaper_loop() -> None:
    """Periodically expire overdue guest links and purge ephemeral PJSIP rows."""
    while True:
        await asyncio.sleep(30)
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    cleanup_expired_guest_links(conn)
        except Exception:
            pass


def _issue_refresh_token(conn: Connection, subscriber_id: Any, device_key: str = "default") -> str:
    """Create a cryptographically random refresh token stored SHA-256 hashed in Postgres."""
    settings = get_settings()
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days)
    conn.execute(
        """
        INSERT INTO refresh_tokens (subscriber_id, device_key, token_hash, expires_at)
        VALUES (%s, %s, %s, %s)
        """,
        (subscriber_id, device_key[:128] or "default", token_hash, expires_at),
    )
    return raw


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_pool()
    _seed_lab_passwords()
    try:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                reap_stale_routed_cdrs(conn, get_settings().stale_routed_reaper_minutes)
    except Exception:
        pass
    reaper = asyncio.create_task(_guest_reaper_loop())
    s_boot = get_settings()
    if s_boot.ari_continuity_enabled and s_boot.asterisk_ari_url and not os.environ.get("PYTEST_CURRENT_TEST"):
        ari_orchestrator.start()
    try:
        yield
    finally:
        await ari_orchestrator.stop()
        reaper.cancel()
        with suppress(asyncio.CancelledError):
            await reaper
        close_pool()


_boot_settings = get_settings()

app = FastAPI(
    title="Call_Helper Control API",
    version="0.2.0",
    description="SIM-less auth (zero SMS OTP), multi-number pooling, Private ENUM smart routing, and CDR cost tracking.",
    lifespan=lifespan,
    docs_url="/docs" if _boot_settings.enable_docs else None,
    redoc_url="/redoc" if _boot_settings.enable_docs else None,
    openapi_url="/openapi.json" if _boot_settings.enable_docs else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------- Pydantic Models --------------------


class RegisterRequest(BaseModel):
    account_code: str = Field(..., min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    display_name: str = Field(..., min_length=1, max_length=80)
    email: str | None = Field(default=None, max_length=160)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    ed25519_public_key: str | None = Field(default=None, description="Base64 raw 32-byte Ed25519 public key")
    invite_code: str | None = Field(default=None, max_length=128)


class LoginRequest(BaseModel):
    identifier: str = Field(..., description="Email, account_code, or sip_username")
    password: str = Field(..., min_length=1)


class Ed25519ChallengeRequest(BaseModel):
    identifier: str = Field(..., description="Email, account_code, or sip_username")


class Ed25519VerifyRequest(BaseModel):
    identifier: str
    nonce: str
    signature: str = Field(..., description="Base64 Ed25519 signature over UTF-8 nonce string")
    device_key: str | None = Field(default=None, max_length=128)


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., min_length=16, max_length=256)


class LogoutRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=256)


class DeviceRegisterRequest(BaseModel):
    device_key: str = Field(..., min_length=1, max_length=128)
    ed25519_pubkey_b64: str | None = Field(default=None)
    device_label: str | None = Field(default=None, max_length=120)
    platform: Literal["android", "web", "ios", "desktop"] = "android"


class ClaimNumberRequest(BaseModel):
    number: str | None = Field(default=None, description="Specific pool number or new virtual number/SIP alias; omit to auto-assign next available pool number")
    number_type: Literal["virtual_did", "internal_ip"] = "virtual_did"
    label: str = Field(default="Virtual Line", min_length=1, max_length=64)
    set_active_cli: bool = False


class ReclaimRequest(BaseModel):
    idle_minutes: int | None = Field(default=None, ge=0, le=525600)


class EnumUpsertRequest(BaseModel):
    number: str
    sip_uri: str = Field(..., pattern=r"^sip:.+")
    owner_type: Literal["local", "peered_voip"] = "peered_voip"
    priority: int = Field(default=10, ge=1, le=1000)
    is_reachable: bool = True
    description: str = ""


class RouteResolveRequest(BaseModel):
    target: str
    caller: str | None = None
    override_cli: str | None = None
    call_id: str | None = None
    log_cdr: bool = True
    orig_ip: str | None = None


class CdrFailoverRequest(BaseModel):
    call_id: str
    reason: str = Field(..., min_length=1, max_length=64)
    fallback_target: str = Field(..., min_length=1, max_length=64)
    fallback_sip_target: str | None = None
    term_public_ip: str | None = None


class CdrCompleteRequest(BaseModel):
    call_id: str
    disposition: Literal["ANSWERED", "NO_ANSWER", "BUSY", "FAILED"]
    duration_sec: int = Field(default=0, ge=0)
    billsec: int = Field(default=0, ge=0)
    orig_public_ip: str | None = None
    term_public_ip: str | None = None


class ConsentRecordRequest(BaseModel):
    policy_version: str = Field(..., min_length=1, max_length=32)
    consent_type: Literal[
        "dpdp_data_processing",
        "emergency_112_disclosure",
        "cdr_retention_notice",
    ]
    granted: bool


class GuestLinkCreateRequest(BaseModel):
    host: str | None = Field(default=None, max_length=128)
    ttl_seconds: int = Field(default=600, ge=30, le=600)


class GuestLinkAcceptRequest(BaseModel):
    host: str | None = Field(default=None, max_length=128)


class PushTokenRegisterRequest(BaseModel):
    account: str | None = Field(default=None, max_length=64)
    device_id: str = Field(..., min_length=1, max_length=128)
    fcm_token: str = Field(..., min_length=16, max_length=4096)
    platform: Literal["android"] = "android"
    app_version: str = Field(default="unknown", min_length=1, max_length=64)


class PushIncomingCallRequest(BaseModel):
    callee_account: str = Field(..., min_length=1, max_length=64)
    call_id: str = Field(..., min_length=1, max_length=128)
    caller_cli: str = Field(..., min_length=1, max_length=64)
    ttl_seconds: int = Field(default=25, ge=5, le=60)


# -------------------- Health --------------------


@app.get("/health")
def health(conn: Connection = Depends(get_conn)) -> dict[str, str]:
    conn.execute("SELECT 1").fetchone()
    return {"status": "ok", "service": "control-api"}


# -------------------- Helper --------------------


def _serialize_subscriber(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "account_code": row["account_code"],
        "display_name": row["display_name"],
        "email": row["email"],
        "sip_username": row["sip_username"],
        "sip_realm": row["sip_realm"],
        "auth_method": row["auth_method"],
        "has_ed25519_key": bool(row.get("ed25519_public_key")),
        "fallback_pstn_number": row.get("fallback_pstn_number"),
        "is_active": row["is_active"],
    }


def _find_subscriber_by_identifier(conn: Connection, identifier: str) -> dict[str, Any] | None:
    return conn.execute(
        """
        SELECT id, account_code, display_name, email, sip_username, sip_realm,
               auth_method, password_hash, ed25519_public_key, is_active, created_at
        FROM subscribers
        WHERE (account_code = %s OR sip_username = %s OR LOWER(email) = LOWER(%s))
          AND is_active = TRUE
        LIMIT 1
        """,
        (identifier, identifier, identifier),
    ).fetchone()


def _client_ip(request: Request) -> str:
    """Resolve client IP safely; never trust X-Forwarded-For unless peer is trusted AND secret matches."""
    peer = request.client.host if request.client else "unknown"
    settings = get_settings()
    provided_secret = request.headers.get("x-proxy-secret", "")
    is_trusted_proxy = (
        peer in settings.trusted_proxies
        and bool(settings.proxy_shared_secret)
        and bool(provided_secret)
        and hmac.compare_digest(provided_secret, settings.proxy_shared_secret)
    )
    if is_trusted_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        hops = [h.strip() for h in fwd.split(",") if h.strip()]
        if hops:
            for hop in reversed(hops):
                if hop not in settings.trusted_proxies:
                    return hop
            return hops[0]
    return peer


def _subscriber_owns_cdr(conn: Connection, sub: dict[str, Any], cdr_row: dict[str, Any]) -> bool:
    """Verify whether the authenticated subscriber owns a CDR row (caller or callee side)."""
    acct_set = {sub["account_code"], sub["sip_username"], f"{sub['account_code']}-sip"}
    if cdr_row.get("caller_account") in acct_set or cdr_row.get("callee_normalized") in acct_set:
        return True
    num_rows = conn.execute(
        "SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s",
        (sub["id"],),
    ).fetchall()
    owned_numbers = {r["number_e164"] for r in num_rows}
    if cdr_row.get("caller_cli") in owned_numbers or cdr_row.get("callee_normalized") in owned_numbers:
        return True
    return False


# -------------------- SIM-less Auth Endpoints --------------------


@app.post("/api/v1/auth/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    auth_ip_limiter.check(f"reg:{_client_ip(request)}")
    settings = get_settings()
    if settings.registration_mode == "invite_only":
        expected_code = settings.registration_invite_code
        provided_code = (payload.invite_code or "").strip()
        if not expected_code or not provided_code or not hmac.compare_digest(provided_code, expected_code):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Valid invite code required for registration",
            )
    count_row = conn.execute("SELECT COUNT(*)::int AS cnt FROM subscribers").fetchone()
    if count_row and int(count_row["cnt"]) >= settings.max_subscribers:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Subscriber capacity limit reached",
        )
    if not payload.password and not payload.ed25519_public_key:
        raise HTTPException(
            status_code=400,
            detail="Provide either password or ed25519_public_key (zero SMS OTP).",
        )

    pw_hash = hash_password(payload.password) if payload.password else None
    pub_key = normalize_ed25519_public_key(payload.ed25519_public_key) if payload.ed25519_public_key else None
    auth_method = "ed25519" if (pub_key and not pw_hash) else "password"

    try:
        with conn.transaction():
            sub = conn.execute(
                """
                INSERT INTO subscribers (
                    account_code, display_name, email, sip_username, sip_realm,
                    auth_method, password_hash, ed25519_public_key
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, account_code, display_name, email, sip_username, sip_realm,
                          auth_method, ed25519_public_key, is_active
                """,
                (
                    payload.account_code,
                    payload.display_name,
                    payload.email,
                    payload.account_code,
                    settings.sip_domain,
                    auth_method,
                    pw_hash,
                    pub_key,
                ),
            ).fetchone()
            # Automatically register internal SIP alias in Private ENUM (₹0.00/min)
            sync_enum_for_local_number(
                conn,
                normalize_number(payload.account_code),
                sub["sip_username"],
                settings.sip_domain,
                "Internal Account",
            )
            # Provision dynamic Asterisk PJSIP Realtime endpoint (MD5 hashed, zero plaintext password in DB)
            sip_secret = derive_sip_password(sub["sip_username"], settings.sip_domain)
            _provision_pjsip_realtime(
                conn,
                sub["sip_username"],
                sub["display_name"],
                sip_secret,
                settings.sip_domain,
                sub["account_code"],
            )
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="account_code, email, or ed25519_public_key already exists") from exc

    token = create_access_token(sub)
    with conn.transaction():
        refresh = _issue_refresh_token(conn, sub["id"])
    return {
        "access_token": token,
        "refresh_token": refresh,
        "token_type": "bearer",
        "subscriber": _serialize_subscriber(sub),
    }


@app.post("/api/v1/auth/login")
def login(payload: LoginRequest, request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    ip = _client_ip(request)
    burst_key = f"burst:{ip}"
    acct_key = f"login_acct:{ip}:{payload.identifier.strip().lower()}"
    ip_auth_burst_limiter.check(burst_key)
    login_failure_limiter.check(acct_key)

    sub = _find_subscriber_by_identifier(conn, payload.identifier)
    if sub is None or not verify_password(payload.password, sub["password_hash"]):
        login_failure_limiter.record_failure(acct_key)
        ip_auth_burst_limiter.record_failure(burst_key)
        raise HTTPException(status_code=401, detail="Invalid credentials")

    login_failure_limiter.clear(acct_key)
    token = create_access_token(sub)
    with conn.transaction():
        refresh = _issue_refresh_token(conn, sub["id"])
    return {
        "access_token": token,
        "refresh_token": refresh,
        "token_type": "bearer",
        "subscriber": _serialize_subscriber(sub),
    }


@app.post("/api/v1/auth/ed25519/challenge")
def ed25519_challenge(payload: Ed25519ChallengeRequest, request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    """Always return HTTP 200 with identical shape to prevent username enumeration (M3)."""
    auth_ip_limiter.check(f"chal:{_client_ip(request)}")
    settings = get_settings()
    nonce = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=settings.challenge_ttl_seconds)

    sub = _find_subscriber_by_identifier(conn, payload.identifier)
    if sub is not None and sub["ed25519_public_key"]:
        conn.execute(
            """
            INSERT INTO auth_challenges (subscriber_id, nonce, expires_at)
            VALUES (%s, %s, %s)
            """,
            (sub["id"], nonce, expires_at),
        )
    return {"nonce": nonce, "expires_at": expires_at.isoformat()}


@app.post("/api/v1/auth/ed25519/verify")
def ed25519_verify(payload: Ed25519VerifyRequest, request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    ip = _client_ip(request)
    burst_key = f"burst:{ip}"
    acct_key = f"ed_acct:{ip}:{payload.identifier.strip().lower()}"
    ip_auth_burst_limiter.check(burst_key)
    login_failure_limiter.check(acct_key)

    sub = _find_subscriber_by_identifier(conn, payload.identifier)
    if sub is None or not sub["ed25519_public_key"]:
        login_failure_limiter.record_failure(acct_key)
        ip_auth_burst_limiter.record_failure(burst_key)
        raise HTTPException(status_code=401, detail="Invalid subscriber or missing Ed25519 key")

    with conn.transaction():
        chal = conn.execute(
            """
            SELECT id, nonce, expires_at, used_at
            FROM auth_challenges
            WHERE subscriber_id = %s AND nonce = %s
            FOR UPDATE
            """,
            (sub["id"], payload.nonce),
        ).fetchone()
        if chal is None or chal["used_at"] is not None:
            login_failure_limiter.record_failure(acct_key)
            ip_auth_burst_limiter.record_failure(burst_key)
            raise HTTPException(status_code=401, detail="Challenge nonce not found or already used")
        if chal["expires_at"] < datetime.now(timezone.utc):
            login_failure_limiter.record_failure(acct_key)
            ip_auth_burst_limiter.record_failure(burst_key)
            raise HTTPException(status_code=401, detail="Challenge nonce expired")
        if not verify_ed25519_signature(sub["ed25519_public_key"], payload.nonce, payload.signature):
            login_failure_limiter.record_failure(acct_key)
            ip_auth_burst_limiter.record_failure(burst_key)
            raise HTTPException(status_code=401, detail="Invalid Ed25519 signature")

        conn.execute("UPDATE auth_challenges SET used_at = NOW() WHERE id = %s", (chal["id"],))
        refresh = _issue_refresh_token(conn, sub["id"], payload.device_key or "ed25519")

    login_failure_limiter.clear(acct_key)
    token = create_access_token(sub)
    return {
        "access_token": token,
        "refresh_token": refresh,
        "token_type": "bearer",
        "subscriber": _serialize_subscriber(sub),
    }


@app.post("/api/v1/auth/refresh")
def refresh_auth_token(payload: RefreshTokenRequest, request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    """Rotate a valid device-bound refresh token and return a fresh short-TTL access JWT (DEF-21)."""
    auth_ip_limiter.check(f"refresh:{_client_ip(request)}")
    token_hash = hashlib.sha256(payload.refresh_token.encode("utf-8")).hexdigest()
    with conn.transaction():
        row = conn.execute(
            """
            SELECT rt.id, rt.subscriber_id, rt.device_key, rt.expires_at, rt.revoked_at,
                   s.id AS sub_id, s.account_code, s.display_name, s.email, s.sip_username,
                   s.sip_realm, s.auth_method, s.ed25519_public_key, s.is_active
            FROM refresh_tokens rt
            JOIN subscribers s ON s.id = rt.subscriber_id
            WHERE rt.token_hash = %s
            FOR UPDATE OF rt
            """,
            (token_hash,),
        ).fetchone()
        if row is None or row["revoked_at"] is not None or not row["is_active"]:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked refresh token")
        if row["expires_at"] < datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired")
        conn.execute("UPDATE refresh_tokens SET revoked_at = NOW() WHERE id = %s", (row["id"],))
        new_refresh = _issue_refresh_token(conn, row["subscriber_id"], row["device_key"])
        sub = {
            "id": row["sub_id"],
            "account_code": row["account_code"],
            "display_name": row["display_name"],
            "email": row["email"],
            "sip_username": row["sip_username"],
            "sip_realm": row["sip_realm"],
            "auth_method": row["auth_method"],
            "ed25519_public_key": row["ed25519_public_key"],
            "is_active": row["is_active"],
        }
    return {
        "access_token": create_access_token(sub),
        "refresh_token": new_refresh,
        "token_type": "bearer",
        "subscriber": _serialize_subscriber(sub),
    }


@app.post("/api/v1/auth/logout")
def logout(payload: LogoutRequest, conn: Connection = Depends(get_conn)) -> dict[str, bool]:
    if payload.refresh_token:
        token_hash = hashlib.sha256(payload.refresh_token.encode("utf-8")).hexdigest()
        conn.execute("UPDATE refresh_tokens SET revoked_at = NOW() WHERE token_hash = %s AND revoked_at IS NULL", (token_hash,))
    return {"ok": True}


@app.get("/api/v1/devices")
def list_devices(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, device_key, ed25519_pubkey_b64, device_label, platform, revoked_at, created_at
        FROM devices
        WHERE subscriber_id = %s AND revoked_at IS NULL
        ORDER BY created_at DESC
        """,
        (sub["id"],),
    ).fetchall()
    return [{**r, "id": str(r["id"])} for r in rows]


@app.post("/api/v1/devices", status_code=status.HTTP_201_CREATED)
def register_device(
    payload: DeviceRegisterRequest,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    pub_key = normalize_ed25519_public_key(payload.ed25519_pubkey_b64) if payload.ed25519_pubkey_b64 else None
    row = conn.execute(
        """
        INSERT INTO devices (subscriber_id, device_key, ed25519_pubkey_b64, device_label, platform, revoked_at)
        VALUES (%s, %s, %s, %s, %s, NULL)
        ON CONFLICT (subscriber_id, device_key) DO UPDATE
            SET ed25519_pubkey_b64 = COALESCE(EXCLUDED.ed25519_pubkey_b64, devices.ed25519_pubkey_b64),
                device_label = COALESCE(EXCLUDED.device_label, devices.device_label),
                platform = EXCLUDED.platform,
                revoked_at = NULL
        RETURNING id, device_key, ed25519_pubkey_b64, device_label, platform, revoked_at, created_at
        """,
        (sub["id"], payload.device_key, pub_key, payload.device_label, payload.platform),
    ).fetchone()
    return {**row, "id": str(row["id"])}


@app.delete("/api/v1/devices/{device_id}")
def revoke_device(
    device_id: UUID,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    row = conn.execute(
        """
        UPDATE devices
        SET revoked_at = NOW()
        WHERE id = %s AND subscriber_id = %s AND revoked_at IS NULL
        RETURNING id, device_key
        """,
        (device_id, sub["id"]),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Device not found")
    conn.execute(
        "UPDATE refresh_tokens SET revoked_at = NOW() WHERE subscriber_id = %s AND device_key = %s AND revoked_at IS NULL",
        (sub["id"], row["device_key"]),
    )
    return {"revoked": True, "id": str(row["id"]), "device_key": row["device_key"]}


@app.get("/api/v1/auth/me")
def me(sub: dict[str, Any] = Depends(get_current_subscriber)) -> dict[str, Any]:
    return _serialize_subscriber(sub)


@app.get("/api/v1/auth/consent")
def list_my_consents(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, policy_version, consent_type, granted, ip_address, user_agent, recorded_at
        FROM subscriber_consents
        WHERE subscriber_id = %s
        ORDER BY recorded_at DESC
        LIMIT 100
        """,
        (sub["id"],),
    ).fetchall()
    return [{**r, "id": str(r["id"])} for r in rows]


@app.post("/api/v1/auth/consent", status_code=status.HTTP_201_CREATED)
def record_my_consent(
    payload: ConsentRecordRequest,
    request: Request,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    client_ip = _client_ip(request)[:64]
    ua = (request.headers.get("user-agent") or "")[:255] or None
    row = conn.execute(
        """
        INSERT INTO subscriber_consents (subscriber_id, policy_version, consent_type, granted, ip_address, user_agent)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id, policy_version, consent_type, granted, ip_address, user_agent, recorded_at
        """,
        (sub["id"], payload.policy_version, payload.consent_type, payload.granted, client_ip, ua),
    ).fetchone()
    return {**row, "id": str(row["id"])}


@app.get("/api/v1/auth/export")
def export_my_data(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """DPDP Act 2023 Section 11 portable self-service data export (strictly row-scoped)."""
    acct = sub["account_code"]
    sip_user = sub["sip_username"]
    sip_alias = f"{acct}-sip"
    sub_id = sub["id"]

    numbers = conn.execute(
        """
        SELECT id, number_e164, number_type, label, is_default_cli, pool_status, is_active, claimed_at, last_used_at, created_at
        FROM virtual_numbers
        WHERE subscriber_id = %s
        ORDER BY created_at ASC
        """,
        (sub_id,),
    ).fetchall()
    devices = conn.execute(
        """
        SELECT id, device_key, device_label, platform, revoked_at, created_at
        FROM devices
        WHERE subscriber_id = %s
        ORDER BY created_at DESC
        """,
        (sub_id,),
    ).fetchall()
    push_rows = conn.execute(
        """
        SELECT id, device_id, platform, fcm_token, app_version, active, updated_at
        FROM device_push_tokens
        WHERE account = %s
        ORDER BY updated_at DESC
        """,
        (acct,),
    ).fetchall()
    consents = conn.execute(
        """
        SELECT id, policy_version, consent_type, granted, ip_address, user_agent, recorded_at
        FROM subscriber_consents
        WHERE subscriber_id = %s
        ORDER BY recorded_at DESC
        """,
        (sub_id,),
    ).fetchall()
    cdrs = conn.execute(
        """
        SELECT id, call_id, caller_account, caller_cli, callee_raw, callee_normalized,
               route_decision, attempted_route, final_route, failover_reason, failover_ms,
               cost_per_min_inr, estimated_cost_inr, disposition, duration_sec, billsec,
               started_at, ended_at, orig_public_ip, term_public_ip
        FROM call_detail_records
        WHERE (
              caller_account IN (%s, %s, %s)
              OR callee_normalized IN (%s, %s)
              OR caller_cli IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
              OR callee_normalized IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
        )
        ORDER BY id DESC
        LIMIT 500
        """,
        (acct, sip_user, sip_alias, acct, sip_user, sub_id, sub_id),
    ).fetchall()
    for c in cdrs:
        c["cost_per_min_inr"] = float(c["cost_per_min_inr"])
        c["estimated_cost_inr"] = float(c["estimated_cost_inr"])

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "dpdp_notice": "DPDP Act 2023 self-service data export (scoped strictly to authenticated subscriber).",
        "subscriber": _serialize_subscriber(sub),
        "virtual_numbers": [{**r, "id": str(r["id"])} for r in numbers],
        "devices": [{**r, "id": str(r["id"])} for r in devices],
        "push_tokens": [
            {
                "id": str(r["id"]),
                "device_id": r["device_id"],
                "platform": r["platform"],
                "token_preview": f"{r['fcm_token'][:6]}...{r['fcm_token'][-4:]}" if r.get("fcm_token") and len(r["fcm_token"]) > 12 else "***",
                "app_version": r["app_version"],
                "active": r["active"],
                "updated_at": r["updated_at"],
            }
            for r in push_rows
        ],
        "consents": [{**r, "id": str(r["id"])} for r in consents],
        "cdrs": cdrs,
    }


@app.get("/api/v1/auth/sip-credentials")
def get_sip_credentials(
    host: str | None = Query(default=None, description="Browser host for constructing wss:// URL"),
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """Return WebRTC SIP WSS config from Postgres PJSIP Realtime + ephemeral TURN REST creds."""
    settings = get_settings()
    acct = sub["account_code"]
    auth_row = conn.execute(
        "SELECT username, realm, auth_type, md5_cred FROM ps_auths WHERE id = %s",
        (sub["sip_username"],),
    ).fetchone()
    if auth_row and auth_row["md5_cred"]:
        sip_realm = auth_row["realm"] or settings.sip_domain
        sip_password = settings.sip_seed_passwords.get(acct) or derive_sip_password(sub["sip_username"], sip_realm)
    else:
        sip_password = settings.sip_seed_passwords.get(acct)
        sip_realm = settings.sip_domain
    if not sip_password:
        raise HTTPException(
            status_code=404,
            detail=f"No WebRTC SIP endpoint provisioned for account '{acct}'.",
        )

    ws_host = (host or "localhost").split(":")[0].strip() or "localhost"
    # Use advertised LAN/Tailscale IP for STUN/TURN so USB-attached phones can reach
    # UDP 3478 + relay ports 49160-49200 even when WSS/HTTPS travels over localhost tunnels.
    ice_host = (
        settings.external_media_ip
        if ws_host in ("localhost", "127.0.0.1") and settings.external_media_ip not in ("", "127.0.0.1")
        else ws_host
    )
    # Ephemeral Coturn REST API credentials (RFC draft-uberti-behave-turn-rest-00)
    turn_username = f"{int(time.time()) + 3600}:{acct}"
    turn_credential = ""
    if settings.turn_auth_secret:
        digest = hmac.new(
            settings.turn_auth_secret.encode("utf-8"),
            turn_username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
        turn_credential = base64.b64encode(digest).decode("ascii")

    return {
        "sip_username": sub["sip_username"],
        "sip_password": sip_password,
        "sip_domain": sip_realm,
        "sip_uri": f"sip:{sub['sip_username']}@{sip_realm}",
        "wss_url": f"wss://{ws_host}:{settings.sip_wss_port}/ws",
        "signal_wss_url": f"wss://{ws_host}:{settings.signal_wss_port}/api/v1/ws/signal",
        "network_mode": settings.network_mode,
        "media_ip": ice_host,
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
                    {
                        "urls": f"turns:{ice_host}:{settings.turn_tls_port}?transport=tcp",
                        "username": turn_username,
                        "credential": turn_credential,
                    },
                ]
                if turn_credential
                else []
            ),
        ],
    }


# -------------------- Multi-Number Management & Pool --------------------


@app.get("/api/v1/numbers")
def list_my_numbers(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT id, number_e164, number_type, label, is_default_cli,
               pool_status, is_active, claimed_at, last_used_at, created_at
        FROM virtual_numbers
        WHERE subscriber_id = %s
        ORDER BY is_default_cli DESC, created_at ASC
        """,
        (sub["id"],),
    ).fetchall()
    active_cli = next((r["number_e164"] for r in rows if r["is_default_cli"]), sub["account_code"])
    return {
        "account_code": sub["account_code"],
        "active_cli": active_cli,
        "numbers": [{**r, "id": str(r["id"])} for r in rows],
    }


@app.post("/api/v1/numbers/claim", status_code=status.HTTP_201_CREATED)
def claim_number(
    payload: ClaimNumberRequest,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    settings = get_settings()
    with conn.transaction():
        # Check whether subscriber already has a default CLI
        has_default = conn.execute(
            """
            SELECT 1 FROM virtual_numbers
            WHERE subscriber_id = %s AND is_default_cli = TRUE
            """,
            (sub["id"],),
        ).fetchone()
        make_default = payload.set_active_cli or (has_default is None)

        if make_default:
            conn.execute(
                "UPDATE virtual_numbers SET is_default_cli = FALSE WHERE subscriber_id = %s AND is_default_cli = TRUE",
                (sub["id"],),
            )

        if payload.number is None:
            # Auto-claim next available virtual DID from pool
            avail = conn.execute(
                """
                SELECT id FROM virtual_numbers
                WHERE subscriber_id IS NULL AND pool_status = 'available' AND number_type = 'virtual_did'
                ORDER BY number_e164 ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """
            ).fetchone()
            if avail is None:
                raise HTTPException(status_code=409, detail="No available numbers left in pool")
            row = conn.execute(
                """
                UPDATE virtual_numbers
                SET subscriber_id = %s,
                    label = %s,
                    is_default_cli = %s,
                    pool_status = 'active',
                    is_active = TRUE,
                    claimed_at = NOW(),
                    last_used_at = NOW()
                WHERE id = %s
                RETURNING id, number_e164, number_type, label, is_default_cli, pool_status, claimed_at, last_used_at
                """,
                (sub["id"], payload.label, make_default, avail["id"]),
            ).fetchone()
        else:
            norm = normalize_number(payload.number)
            existing = conn.execute(
                "SELECT id, subscriber_id, pool_status FROM virtual_numbers WHERE number_e164 = %s FOR UPDATE",
                (norm,),
            ).fetchone()
            if existing is None:
                row = conn.execute(
                    """
                    INSERT INTO virtual_numbers (
                        subscriber_id, number_e164, number_type, label,
                        is_default_cli, pool_status, is_active, claimed_at, last_used_at
                    )
                    VALUES (%s, %s, %s, %s, %s, 'active', TRUE, NOW(), NOW())
                    RETURNING id, number_e164, number_type, label, is_default_cli, pool_status, claimed_at, last_used_at
                    """,
                    (sub["id"], norm, payload.number_type, payload.label, make_default),
                ).fetchone()
            elif existing["subscriber_id"] is None and existing["pool_status"] in ("available", "reclaimed"):
                row = conn.execute(
                    """
                    UPDATE virtual_numbers
                    SET subscriber_id = %s,
                        label = %s,
                        is_default_cli = %s,
                        pool_status = 'active',
                        is_active = TRUE,
                        claimed_at = NOW(),
                        last_used_at = NOW()
                    WHERE id = %s
                    RETURNING id, number_e164, number_type, label, is_default_cli, pool_status, claimed_at, last_used_at
                    """,
                    (sub["id"], payload.label, make_default, existing["id"]),
                ).fetchone()
            else:
                raise HTTPException(status_code=409, detail=f"Number {norm} is already claimed")

        sync_enum_for_local_number(conn, row["number_e164"], sub["sip_username"], settings.sip_domain, row["label"])

    return {**row, "id": str(row["id"])}


@app.post("/api/v1/numbers/{number_id}/active-cli")
def set_active_cli(
    number_id: UUID,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        target = conn.execute(
            """
            SELECT id, number_e164 FROM virtual_numbers
            WHERE id = %s AND subscriber_id = %s AND is_active = TRUE
            FOR UPDATE
            """,
            (number_id, sub["id"]),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="Number not owned by subscriber")

        conn.execute(
            "UPDATE virtual_numbers SET is_default_cli = FALSE WHERE subscriber_id = %s AND is_default_cli = TRUE",
            (sub["id"],),
        )
        updated = conn.execute(
            """
            UPDATE virtual_numbers
            SET is_default_cli = TRUE, pool_status = 'active', last_used_at = NOW()
            WHERE id = %s
            RETURNING id, number_e164, label, is_default_cli, pool_status
            """,
            (number_id,),
        ).fetchone()
    return {**updated, "id": str(updated["id"])}


@app.post("/api/v1/numbers/{number_id}/release")
def release_number(
    number_id: UUID,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        row = conn.execute(
            """
            UPDATE virtual_numbers
            SET subscriber_id = NULL,
                is_default_cli = FALSE,
                pool_status = 'available',
                claimed_at = NULL
            WHERE id = %s AND subscriber_id = %s
            RETURNING id, number_e164, pool_status
            """,
            (number_id, sub["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Number not owned by subscriber")
        conn.execute(
            """
            UPDATE private_enum_records
            SET is_reachable = FALSE, updated_at = NOW()
            WHERE number_e164 = %s AND owner_type = 'local'
            """,
            (row["number_e164"],),
        )
    return {**row, "id": str(row["id"])}


@app.get("/api/v1/numbers/pool")
def get_pool_status(
    actor: dict[str, Any] | None = Depends(require_user_or_internal),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """Return pool counts + strictly scoped rows (DEF-01: zero cross-account data exposure)."""
    counts = conn.execute(
        """
        SELECT pool_status, COUNT(*)::int AS count
        FROM virtual_numbers
        GROUP BY pool_status
        """
    ).fetchall()
    if actor is None:
        # Internal / admin caller: full inventory
        rows = conn.execute(
            """
            SELECT vn.id, vn.number_e164, vn.number_type, vn.pool_status,
                   vn.is_default_cli, vn.label, vn.last_used_at, s.account_code
            FROM virtual_numbers vn
            LEFT JOIN subscribers s ON s.id = vn.subscriber_id
            ORDER BY vn.pool_status, vn.number_e164
            """
        ).fetchall()
    else:
        # Authenticated subscriber: own numbers + unassigned available pool DIDs only
        rows = conn.execute(
            """
            SELECT vn.id, vn.number_e164, vn.number_type, vn.pool_status,
                   vn.is_default_cli, vn.label,
                   CASE WHEN vn.subscriber_id = %s THEN vn.last_used_at ELSE NULL END AS last_used_at,
                   CASE WHEN vn.subscriber_id = %s THEN s.account_code ELSE NULL END AS account_code
            FROM virtual_numbers vn
            LEFT JOIN subscribers s ON s.id = vn.subscriber_id
            WHERE vn.subscriber_id = %s OR vn.subscriber_id IS NULL
            ORDER BY vn.pool_status, vn.number_e164
            """,
            (actor["id"], actor["id"], actor["id"]),
        ).fetchall()
    return {
        "summary": {r["pool_status"]: r["count"] for r in counts},
        "numbers": [{**r, "id": str(r["id"])} for r in rows],
    }


@app.post("/api/v1/numbers/pool/reclaim")
def trigger_pool_reclaim(
    payload: ReclaimRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    settings = get_settings()
    idle_mins = settings.default_idle_reclaim_minutes if payload.idle_minutes is None else payload.idle_minutes
    with conn.transaction():
        reclaimed = reclaim_idle_numbers(conn, idle_mins)
    return {
        "idle_threshold_minutes": idle_mins,
        "reclaimed_count": len(reclaimed),
        "reclaimed": [
            {
                "id": str(r["id"]),
                "number_e164": r["number_e164"],
                "pool_status": r["pool_status"],
                "previous_subscriber_id": str(r["previous_subscriber_id"]) if r["previous_subscriber_id"] else None,
            }
            for r in reclaimed
        ],
    }


# -------------------- Private ENUM & Smart Hybrid Router --------------------


@app.get("/api/v1/enum")
def list_enum_records(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> list[dict[str, Any]]:
    own_sip_uri = f"sip:{sub['sip_username']}@{sub['sip_realm']}"
    return conn.execute(
        """
        SELECT id, number_e164, sip_uri, owner_type, priority, is_reachable, description, updated_at
        FROM private_enum_records
        WHERE owner_type = 'peered_voip'
           OR number_e164 IN (%s, %s)
           OR sip_uri = %s
           OR number_e164 IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
        ORDER BY owner_type, number_e164
        """,
        (sub["account_code"], sub["sip_username"], own_sip_uri, sub["id"]),
    ).fetchall()


@app.post("/api/v1/enum", status_code=status.HTTP_201_CREATED)
def upsert_enum_record(
    payload: EnumUpsertRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    norm = normalize_number(payload.number)
    return conn.execute(
        """
        INSERT INTO private_enum_records (number_e164, sip_uri, owner_type, priority, is_reachable, description)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (number_e164) DO UPDATE
            SET sip_uri = EXCLUDED.sip_uri,
                owner_type = EXCLUDED.owner_type,
                priority = EXCLUDED.priority,
                is_reachable = EXCLUDED.is_reachable,
                description = EXCLUDED.description,
                updated_at = NOW()
        RETURNING id, number_e164, sip_uri, owner_type, priority, is_reachable, description, updated_at
        """,
        (norm, payload.sip_uri, payload.owner_type, payload.priority, payload.is_reachable, payload.description),
    ).fetchone()


@app.get("/api/v1/trunk/status")
def trunk_status(
    _actor: dict[str, Any] | None = Depends(require_user_or_internal),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """Return active outbound trunk mode and PSTN safety budget usage (zero secrets)."""
    settings = get_settings()
    used_sec = get_daily_real_pstn_used_seconds(conn)
    budget_sec = settings.pstn_daily_budget_minutes * 60
    return {
        "trunk_mode": settings.trunk_mode,
        "real_sip_configured": bool(settings.real_sip_host),
        "real_sip_transport": settings.real_sip_transport,
        "allowlist_count": len(get_pstn_allowlist()),
        "max_call_seconds": settings.pstn_max_call_seconds,
        "daily_budget_minutes": settings.pstn_daily_budget_minutes,
        "daily_used_seconds": used_sec,
        "daily_used_minutes": round(used_sec / 60, 2),
        "budget_remaining_minutes": round(max(0, budget_sec - used_sec) / 60, 2),
    }


@app.get("/api/v1/route/preview")
def route_preview_get(
    target: str = Query(..., min_length=1),
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """Authenticated read-only route preview for dialpad badge (never writes CDRs)."""
    with conn.transaction():
        result = resolve_route(conn, target, sub["account_code"], None, None, False, asterisk_mode=False)
    http_err = result.pop("_http_error", None)
    if http_err:
        raise HTTPException(status_code=http_err["status_code"], detail=http_err["detail"])
    return result


@app.get("/api/v1/route/resolve")
def route_resolve_get(
    target: str = Query(..., min_length=1),
    caller: str | None = Query(default=None),
    override_cli: str | None = Query(default=None),
    call_id: str | None = Query(default=None),
    log_cdr: bool = Query(default=True),
    asterisk: bool = Query(default=False),
    orig_ip: str | None = Query(default=None),
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        result = resolve_route(
            conn,
            target,
            caller,
            override_cli,
            call_id,
            log_cdr,
            asterisk_mode=asterisk,
            orig_ip=orig_ip,
        )
    http_err = result.pop("_http_error", None)
    if http_err:
        raise HTTPException(status_code=http_err["status_code"], detail=http_err["detail"])
    return result


@app.post("/api/v1/route/resolve")
def route_resolve_post(
    payload: RouteResolveRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        result = resolve_route(
            conn,
            payload.target,
            payload.caller,
            payload.override_cli,
            payload.call_id,
            payload.log_cdr,
            orig_ip=payload.orig_ip,
        )
    http_err = result.pop("_http_error", None)
    if http_err:
        raise HTTPException(status_code=http_err["status_code"], detail=http_err["detail"])
    return result


# -------------------- Call Detail Records (Row-Scoped User JWT) --------------------


@app.get("/api/v1/cdrs")
def list_cdrs(
    limit: int = Query(default=50, ge=1, le=500),
    route_decision: Literal[
        "ROUTE_FREE_IP",
        "ROUTE_MOCK_CARRIER",
        "ROUTE_FAILOVER_CARRIER",
        "ROUTE_GUEST_WEB_IP",
        "ROUTE_REAL_PSTN",
        "ROUTE_BLOCKED_PSTN",
    ] | None = Query(default=None),
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> list[dict[str, Any]]:
    acct = sub["account_code"]
    sip_user = sub["sip_username"]
    sip_alias = f"{acct}-sip"
    sub_id = sub["id"]
    if route_decision:
        rows = conn.execute(
            """
            SELECT * FROM call_detail_records
            WHERE COALESCE(final_route, route_decision) = %s
              AND (
                  caller_account IN (%s, %s, %s)
                  OR callee_normalized IN (%s, %s)
                  OR caller_cli IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
                  OR callee_normalized IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
              )
            ORDER BY id DESC
            LIMIT %s
            """,
            (route_decision, acct, sip_user, sip_alias, acct, sip_user, sub_id, sub_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM call_detail_records
            WHERE (
                  caller_account IN (%s, %s, %s)
                  OR callee_normalized IN (%s, %s)
                  OR caller_cli IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
                  OR callee_normalized IN (SELECT number_e164 FROM virtual_numbers WHERE subscriber_id = %s)
            )
            ORDER BY id DESC
            LIMIT %s
            """,
            (acct, sip_user, sip_alias, acct, sip_user, sub_id, sub_id, limit),
        ).fetchall()
    for r in rows:
        _decorate_cdr_row(r)
    return rows


def _decorate_cdr_row(r: dict[str, Any]) -> dict[str, Any]:
    r["cost_per_min_inr"] = float(r["cost_per_min_inr"])
    r["estimated_cost_inr"] = float(r["estimated_cost_inr"])
    meta = r.get("metadata") or {}
    if isinstance(meta, dict):
        if "ari_rescued" in meta:
            r["ari_rescued"] = bool(meta["ari_rescued"])
        if "ip_billsec" in meta:
            r["ip_billsec"] = int(meta["ip_billsec"] or 0)
        if "carrier_billsec" in meta:
            r["carrier_billsec"] = int(meta["carrier_billsec"] or 0)
        if meta.get("rescue_ms") is not None:
            r["rescue_ms"] = int(meta["rescue_ms"])
        if meta.get("call_session_id"):
            r["call_session_id"] = str(meta["call_session_id"])
    return r


@app.get("/api/v1/cdrs/by-call-id/{call_id}")
def get_cdr_by_call_id(
    call_id: str,
    optional: bool = Query(default=False),
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM call_detail_records WHERE call_id = %s ORDER BY id DESC LIMIT 1",
        (call_id,),
    ).fetchone()
    if row is None:
        if optional:
            return None
        raise HTTPException(status_code=404, detail=f"No CDR found for call_id={call_id}")
    if not _subscriber_owns_cdr(conn, sub, row):
        raise HTTPException(status_code=403, detail="Forbidden: CDR does not belong to authenticated subscriber")
    return _decorate_cdr_row(row)


@app.get("/api/v1/cdrs/{call_id}/legs")
def get_cdr_legs(
    call_id: str,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM call_detail_records WHERE call_id = %s ORDER BY id DESC LIMIT 1",
        (call_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"No CDR found for call_id={call_id}")
    if not _subscriber_owns_cdr(conn, sub, row):
        raise HTTPException(status_code=403, detail="Forbidden: CDR does not belong to authenticated subscriber")
    meta = row.get("metadata") or {}
    session_id = meta.get("call_session_id") if isinstance(meta, dict) else None
    session = None
    legs: list[dict[str, Any]] = []
    cel_events: list[dict[str, Any]] = []
    if session_id:
        srow = conn.execute("SELECT * FROM call_sessions WHERE call_session_id = %s", (session_id,)).fetchone()
        if srow:
            session = dict(srow)
            for k in ("started_at", "answered_at", "ended_at"):
                if session.get(k):
                    session[k] = session[k].isoformat()
            if session.get("orig_public_ip"):
                session["orig_public_ip"] = str(session["orig_public_ip"])
            if session.get("term_public_ip"):
                session["term_public_ip"] = str(session["term_public_ip"])
        for lr in conn.execute(
            "SELECT * FROM call_legs WHERE call_session_id = %s ORDER BY created_at ASC, leg_id ASC",
            (session_id,),
        ).fetchall():
            item = dict(lr)
            item["cost_inr"] = float(item["cost_inr"])
            for k in ("created_at", "started_at", "answered_at", "ended_at"):
                if item.get(k):
                    item[k] = item[k].isoformat()
            legs.append(item)
        for ce in conn.execute(
            "SELECT * FROM call_cel_events WHERE call_session_id = %s ORDER BY id ASC",
            (session_id,),
        ).fetchall():
            item = dict(ce)
            if item.get("created_at"):
                item["created_at"] = item["created_at"].isoformat()
            cel_events.append(item)
    ip_billsec = sum(l["billsec"] for l in legs if l["leg_type"] == "ip_webrtc")
    carrier_billsec = sum(l["billsec"] for l in legs if l["leg_type"] == "pstn_fallback")
    carrier_cost = round(sum(l["cost_inr"] for l in legs if l["leg_type"] == "pstn_fallback"), 4)
    return {
        "call_id": call_id,
        "call_session_id": session_id,
        "session": session,
        "legs": legs,
        "cel_events": cel_events,
        "split_summary": {
            "ip_billsec": ip_billsec,
            "carrier_billsec": carrier_billsec,
            "ip_cost_inr": 0.0,
            "carrier_cost_inr": carrier_cost,
        },
    }


@app.get("/api/v1/continuity/status")
def api_continuity_status(_internal: None = Depends(require_internal_token)) -> dict[str, Any]:
    return ari_orchestrator.status()


@app.post("/api/v1/continuity/rescue/{call_id}")
async def api_continuity_rescue(
    call_id: str,
    _internal: None = Depends(require_internal_token),
) -> dict[str, Any]:
    res = await ari_orchestrator.trigger_rescue_by_call_id(call_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Call not found"))
    return res


@app.post("/api/v1/cdrs/failover")
def mark_cdr_failover(
    payload: CdrFailoverRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        updated = record_failover(
            conn,
            payload.call_id,
            payload.reason,
            payload.fallback_target,
            payload.fallback_sip_target,
            term_public_ip=payload.term_public_ip,
        )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"No CDR found for call_id={payload.call_id}")
    updated["cost_per_min_inr"] = float(updated["cost_per_min_inr"])
    updated["estimated_cost_inr"] = float(updated["estimated_cost_inr"])
    return updated


@app.post("/api/v1/cdrs/complete")
def finalize_cdr(
    payload: CdrCompleteRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        updated = complete_cdr(
            conn,
            payload.call_id,
            payload.disposition,
            payload.duration_sec,
            payload.billsec,
            orig_public_ip=payload.orig_public_ip,
            term_public_ip=payload.term_public_ip,
        )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"No CDR found for call_id={payload.call_id}")
    updated["cost_per_min_inr"] = float(updated["cost_per_min_inr"])
    updated["estimated_cost_inr"] = float(updated["estimated_cost_inr"])
    return updated


# -------------------- Phase 7: Ephemeral 1-Tap Guest Call Links --------------------


@app.post("/api/v1/guest-links", status_code=status.HTTP_201_CREATED)
def api_create_guest_link(
    payload: GuestLinkCreateRequest,
    request: Request,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    settings = get_settings()
    cli_row = conn.execute(
        """
        SELECT number_e164 FROM virtual_numbers
        WHERE subscriber_id = %s AND is_default_cli = TRUE
        LIMIT 1
        """,
        (sub["id"],),
    ).fetchone()
    caller_cli = cli_row["number_e164"] if cli_row else sub["account_code"]
    host = payload.host or request.headers.get("host") or settings.host_lan_ip
    with conn.transaction():
        return create_guest_link(conn, sub, caller_cli, host, payload.ttl_seconds)


@app.post("/api/v1/guest-links/cleanup")
def api_cleanup_guest_links(
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        cleaned = cleanup_expired_guest_links(conn)
    return {"expired_cleaned_count": len(cleaned), "cleaned_users": cleaned}


@app.get("/api/v1/guest-links/{token}")
def api_get_guest_link(
    token: str,
    request: Request,
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    guest_rate_limiter.check(_client_ip(request))
    with conn.transaction():
        return get_guest_link_public(conn, token)


@app.post("/api/v1/guest-links/{token}/accept")
def api_accept_guest_link(
    token: str,
    request: Request,
    payload: GuestLinkAcceptRequest | None = None,
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    guest_rate_limiter.check(_client_ip(request))
    host = (payload.host if payload and payload.host else None) or request.headers.get("host") or "localhost"
    with conn.transaction():
        return accept_guest_link(conn, token, host)


@app.post("/api/v1/guest-links/{token}/complete")
def api_complete_guest_link(
    token: str,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        row = complete_guest_link(conn, token=token)
    if row is None:
        raise HTTPException(status_code=404, detail="Guest call link not found")
    return {
        "token": row["token"],
        "status": row["status"],
        "guest_sip_user": row["guest_sip_user"],
    }


# -------------------- Phase 15: Device Push Tokens & Internal FCM Wake-Up --------------------


@app.post("/api/v1/devices/push-token")
def api_register_push_token(
    payload: PushTokenRegisterRequest,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    if payload.account and payload.account.strip() != sub["account_code"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot register push token for another account",
        )
    device_id = payload.device_id.strip()
    fcm_token = payload.fcm_token.strip()
    with conn.transaction():
        # Prevent stale token collisions across accounts on shared test devices
        conn.execute(
            """
            UPDATE device_push_tokens
            SET active = FALSE, updated_at = NOW()
            WHERE fcm_token = %s AND account <> %s AND active = TRUE
            """,
            (fcm_token, sub["account_code"]),
        )
        row = conn.execute(
            """
            INSERT INTO device_push_tokens (
                account, device_id, platform, fcm_token, app_version, active, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, TRUE, NOW())
            ON CONFLICT (account, device_id) DO UPDATE
                SET fcm_token = EXCLUDED.fcm_token,
                    platform = EXCLUDED.platform,
                    app_version = EXCLUDED.app_version,
                    active = TRUE,
                    updated_at = NOW()
            RETURNING id, account, device_id, platform, app_version, active, updated_at
            """,
            (sub["account_code"], device_id, payload.platform, fcm_token, payload.app_version.strip()),
        ).fetchone()
    return row


@app.delete("/api/v1/devices/push-token/{device_id}")
def api_delete_push_token(
    device_id: str,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        row = conn.execute(
            """
            DELETE FROM device_push_tokens
            WHERE account = %s AND device_id = %s
            RETURNING id, device_id
            """,
            (sub["account_code"], device_id.strip()),
        ).fetchone()
    return {
        "deleted": row is not None,
        "account": sub["account_code"],
        "device_id": device_id.strip(),
    }


@app.post("/api/v1/push/incoming-call")
def api_push_incoming_call(
    payload: PushIncomingCallRequest,
    _internal: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        return dispatch_incoming_call_push(
            conn,
            callee_account=payload.callee_account.strip(),
            call_id=payload.call_id.strip(),
            caller_cli=payload.caller_cli.strip(),
            ttl_seconds=payload.ttl_seconds,
        )


app.include_router(signaling_router)


# -------------------- Gate 7: Adaptive Path-Selection FSM & Telemetry --------------------


class PathCandidateIn(BaseModel):
    path_tier: str
    reachable: bool = True
    ewma_rtt_ms: float = 0.0
    ewma_loss_pct: float = 0.0
    ewma_jitter_ms: float = 0.0
    marginal_cost_inr: float = 0.0
    security_ok: bool = True
    battery_penalty: float = 0.0
    destination_compat: bool = True
    policy_allowed: bool = True


class PathEvaluateRequest(BaseModel):
    call_session_id: str = Field(min_length=1, max_length=64)
    active_path: str = "direct_ip"
    rtt_ms: float = 0.0
    loss_pct: float = 0.0
    jitter_ms: float = 0.0
    network_lost: bool = False
    rtp_silence_ms: int = 0
    transition_ms: int = 0
    candidates: list[PathCandidateIn] = Field(default_factory=list)


class PathTransitionIn(BaseModel):
    call_session_id: str = Field(min_length=1, max_length=64)
    from_path: str = Field(min_length=1, max_length=32)
    to_path: str = Field(min_length=1, max_length=32)
    fsm_state: str = Field(min_length=1, max_length=32)
    trigger_metric: str = Field(min_length=1, max_length=160)
    score_snapshot: dict[str, Any] = Field(default_factory=dict)
    transition_ms: int = 0
    outcome: str = "APPLIED"


@app.post("/api/v1/path/evaluate")
def api_path_evaluate(
    payload: PathEvaluateRequest,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    acct = sub["account_code"]
    fsm = fsm_registry.get_or_create(acct, payload.call_session_id, initial_path=payload.active_path)
    cands = [PathCandidate(**c.model_dump()) for c in payload.candidates]
    res = fsm.step(
        rtt_ms=payload.rtt_ms,
        loss_pct=payload.loss_pct,
        jitter_ms=payload.jitter_ms,
        candidates=cands,
        network_lost=payload.network_lost,
        rtp_silence_ms=payload.rtp_silence_ms,
        transition_ms=payload.transition_ms,
    )
    if res.transitioned:
        with conn.transaction():
            insert_path_transition(
                conn,
                call_session_id=payload.call_session_id,
                account_code=acct,
                from_path=res.from_path,
                to_path=res.to_path,
                fsm_state=res.fsm_state,
                trigger_metric=res.trigger_metric,
                score_snapshot=res.score_snapshot,
                transition_ms=res.transition_ms,
            )
    return {
        "call_session_id": payload.call_session_id,
        "active_path": res.active_path,
        "fsm_state": res.fsm_state,
        "transitioned": res.transitioned,
        "from_path": res.from_path,
        "to_path": res.to_path,
        "trigger_metric": res.trigger_metric,
        "ewma": res.ewma,
        "ranked_candidates": res.ranked_candidates,
        "score_snapshot": res.score_snapshot,
    }


@app.post("/api/v1/path/transitions", status_code=status.HTTP_201_CREATED)
def api_record_path_transition(
    payload: PathTransitionIn,
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    with conn.transaction():
        row = insert_path_transition(
            conn,
            call_session_id=payload.call_session_id,
            account_code=sub["account_code"],
            from_path=payload.from_path,
            to_path=payload.to_path,
            fsm_state=payload.fsm_state,
            trigger_metric=payload.trigger_metric,
            score_snapshot=payload.score_snapshot,
            transition_ms=payload.transition_ms,
            outcome=payload.outcome,
        )
    row["created_at"] = row["created_at"].isoformat()
    return row


@app.get("/api/v1/path/transitions")
def api_list_path_transitions(
    call_session_id: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    acct = sub["account_code"]
    if call_session_id:
        rows = conn.execute(
            """
            SELECT id, call_session_id, account_code, from_path, to_path,
                   fsm_state, trigger_metric, score_snapshot, transition_ms, outcome, created_at
            FROM path_transition_events
            WHERE account_code = %s AND call_session_id = %s
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (acct, call_session_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, call_session_id, account_code, from_path, to_path,
                   fsm_state, trigger_metric, score_snapshot, transition_ms, outcome, created_at
            FROM path_transition_events
            WHERE account_code = %s
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (acct, limit),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["created_at"] = item["created_at"].isoformat()
        out.append(item)
    return {"account_code": acct, "transitions": out}


def _prom_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "")


@app.get("/api/v1/metrics")
def api_metrics(
    format: Literal["json", "prometheus"] = Query(default="json"),
    _: None = Depends(require_internal_token),
    conn: Connection = Depends(get_conn),
) -> Any:
    """Internal-only operational metrics (JSON or Prometheus text format). Zero PII/secrets."""
    settings = get_settings()

    route_rows = conn.execute(
        """
        SELECT COALESCE(final_route, route_decision, 'UNKNOWN') AS k, COUNT(*) AS cnt
        FROM call_detail_records
        GROUP BY 1
        ORDER BY 1
        """
    ).fetchall()
    cdrs_by_final_route = {str(r["k"]): int(r["cnt"]) for r in route_rows}

    disp_rows = conn.execute(
        """
        SELECT COALESCE(disposition, 'UNKNOWN') AS k, COUNT(*) AS cnt
        FROM call_detail_records
        GROUP BY 1
        ORDER BY 1
        """
    ).fetchall()
    cdrs_by_disposition = {str(r["k"]): int(r["cnt"]) for r in disp_rows}

    offload_row = conn.execute(
        """
        SELECT
            COUNT(*) AS answered_total,
            COUNT(*) FILTER (
                WHERE COALESCE(final_route, route_decision) IN ('ROUTE_FREE_IP', 'ROUTE_GUEST_WEB_IP')
            ) AS answered_ip_free
        FROM call_detail_records
        WHERE disposition = 'ANSWERED'
        """
    ).fetchone()
    answered_total = int(offload_row["answered_total"] or 0)
    answered_ip_free = int(offload_row["answered_ip_free"] or 0)
    ip_offload_ratio_pct = round((answered_ip_free / answered_total) * 100.0, 2) if answered_total > 0 else 0.0

    ip_cov_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_24h,
            COUNT(*) FILTER (WHERE orig_public_ip IS NOT NULL) AS with_orig_ip_24h
        FROM call_detail_records
        WHERE started_at >= NOW() - INTERVAL '24 hours'
        """
    ).fetchone()
    total_24h = int(ip_cov_row["total_24h"] or 0)
    with_orig_ip_24h = int(ip_cov_row["with_orig_ip_24h"] or 0)
    orig_public_ip_coverage_24h_pct = (
        round((with_orig_ip_24h / total_24h) * 100.0, 2) if total_24h > 0 else 0.0
    )

    daily_real_pstn_used_seconds = int(get_daily_real_pstn_used_seconds(conn))
    daily_real_pstn_budget_seconds = int(settings.pstn_daily_budget_minutes) * 60

    subscribers_active = int(
        conn.execute("SELECT COUNT(*) AS cnt FROM subscribers WHERE is_active = TRUE").fetchone()["cnt"] or 0
    )
    push_tokens_active = int(
        conn.execute("SELECT COUNT(*) AS cnt FROM device_push_tokens WHERE active = TRUE").fetchone()["cnt"] or 0
    )
    dpdp_consented_subscribers = int(
        conn.execute(
            "SELECT COUNT(DISTINCT subscriber_id) AS cnt FROM subscriber_consents WHERE granted = TRUE"
        ).fetchone()["cnt"]
        or 0
    )

    ari_raw = ari_orchestrator.status()
    ari_summary = {
        "enabled": bool(ari_raw.get("enabled", False)),
        "connected": bool(ari_raw.get("connected", False)),
        "active_calls": int(ari_raw.get("active_calls", 0)),
        "total_sessions": int(ari_raw.get("total_sessions", 0)),
        "total_rescues": int(ari_raw.get("total_rescues", 0)),
        "reachable_contacts_count": len(ari_raw.get("reachable_contacts") or {}),
    }

    if format == "prometheus":
        lines = [
            "# HELP callhelper_cdrs_total Total CDR records grouped by final route.",
            "# TYPE callhelper_cdrs_total counter",
        ]
        for route_key, count in cdrs_by_final_route.items():
            lines.append(f'callhelper_cdrs_total{{final_route="{_prom_label(route_key)}"}} {count}')
        lines.extend([
            "# HELP callhelper_cdrs_by_disposition_total Total CDR records grouped by disposition.",
            "# TYPE callhelper_cdrs_by_disposition_total counter",
        ])
        for disp_key, count in cdrs_by_disposition.items():
            lines.append(f'callhelper_cdrs_by_disposition_total{{disposition="{_prom_label(disp_key)}"}} {count}')
        lines.extend([
            "# HELP callhelper_ip_offload_ratio_pct Percentage of answered calls routed over free IP tiers.",
            "# TYPE callhelper_ip_offload_ratio_pct gauge",
            f"callhelper_ip_offload_ratio_pct {ip_offload_ratio_pct}",
            "# HELP callhelper_orig_public_ip_coverage_24h_pct Percentage of last-24h CDRs with orig_public_ip populated.",
            "# TYPE callhelper_orig_public_ip_coverage_24h_pct gauge",
            f"callhelper_orig_public_ip_coverage_24h_pct {orig_public_ip_coverage_24h_pct}",
            "# HELP callhelper_daily_real_pstn_used_seconds Real PSTN seconds consumed today.",
            "# TYPE callhelper_daily_real_pstn_used_seconds gauge",
            f"callhelper_daily_real_pstn_used_seconds {daily_real_pstn_used_seconds}",
            "# HELP callhelper_daily_real_pstn_budget_seconds Daily real PSTN budget ceiling in seconds.",
            "# TYPE callhelper_daily_real_pstn_budget_seconds gauge",
            f"callhelper_daily_real_pstn_budget_seconds {daily_real_pstn_budget_seconds}",
            "# HELP callhelper_subscribers_active Active subscriber accounts.",
            "# TYPE callhelper_subscribers_active gauge",
            f"callhelper_subscribers_active {subscribers_active}",
            "# HELP callhelper_push_tokens_active Active device push tokens.",
            "# TYPE callhelper_push_tokens_active gauge",
            f"callhelper_push_tokens_active {push_tokens_active}",
            "# HELP callhelper_dpdp_consented_subscribers Distinct subscribers with granted DPDP consent.",
            "# TYPE callhelper_dpdp_consented_subscribers gauge",
            f"callhelper_dpdp_consented_subscribers {dpdp_consented_subscribers}",
            "# HELP callhelper_ari_connected Whether the ARI continuity WebSocket is connected (1/0).",
            "# TYPE callhelper_ari_connected gauge",
            f"callhelper_ari_connected {1 if ari_summary['connected'] else 0}",
            "# HELP callhelper_ari_active_calls Active calls currently managed by ARI continuity.",
            "# TYPE callhelper_ari_active_calls gauge",
            f"callhelper_ari_active_calls {ari_summary['active_calls']}",
            "# HELP callhelper_ari_total_rescues Total ARI mid-call rescues completed since start.",
            "# TYPE callhelper_ari_total_rescues counter",
            f"callhelper_ari_total_rescues {ari_summary['total_rescues']}",
            "# HELP callhelper_ari_reachable_contacts Currently reachable PJSIP endpoints tracked via ARI.",
            "# TYPE callhelper_ari_reachable_contacts gauge",
            f"callhelper_ari_reachable_contacts {ari_summary['reachable_contacts_count']}",
            "",
        ])
        return PlainTextResponse(
            content="\n".join(lines),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    return {
        "trunk_mode": settings.trunk_mode,
        "cdrs_by_final_route": cdrs_by_final_route,
        "cdrs_by_disposition": cdrs_by_disposition,
        "answered_total": answered_total,
        "answered_ip_free": answered_ip_free,
        "ip_offload_ratio_pct": ip_offload_ratio_pct,
        "orig_ip_last_24h": {
            "total": total_24h,
            "with_orig_ip": with_orig_ip_24h,
            "coverage_pct": orig_public_ip_coverage_24h_pct,
        },
        "orig_public_ip_coverage_24h_pct": orig_public_ip_coverage_24h_pct,
        "daily_real_pstn_used_seconds": daily_real_pstn_used_seconds,
        "daily_real_pstn_budget_seconds": daily_real_pstn_budget_seconds,
        "subscribers_active": subscribers_active,
        "push_tokens_active": push_tokens_active,
        "dpdp_consented_subscribers": dpdp_consented_subscribers,
        "ari": ari_summary,
    }


@app.get("/api/v1/network/summary")
def api_network_summary(
    sub: dict[str, Any] = Depends(get_current_subscriber),
    conn: Connection = Depends(get_conn),
) -> dict[str, Any]:
    """Row-scoped live continuity status and personal IP offload savings for the signed-in subscriber."""
    acct = str(sub["account_code"])
    row = conn.execute(
        """
        SELECT
            COUNT(*) FILTER (WHERE disposition = 'ANSWERED') AS answered_calls,
            COUNT(*) FILTER (
                WHERE disposition = 'ANSWERED'
                  AND COALESCE(final_route, route_decision) IN ('ROUTE_FREE_IP', 'ROUTE_GUEST_WEB_IP')
            ) AS ip_free_calls,
            COALESCE(SUM(billsec) FILTER (
                WHERE disposition = 'ANSWERED'
                  AND COALESCE(final_route, route_decision) IN ('ROUTE_FREE_IP', 'ROUTE_GUEST_WEB_IP')
            ), 0) AS ip_free_seconds,
            COUNT(*) FILTER (
                WHERE disposition = 'ANSWERED'
                  AND COALESCE(final_route, route_decision) IN ('ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER', 'ROUTE_REAL_PSTN')
            ) AS carrier_calls
        FROM call_detail_records
        WHERE caller_account = %s
        """,
        (acct,),
    ).fetchone()
    answered_calls = int(row["answered_calls"] or 0)
    ip_free_calls = int(row["ip_free_calls"] or 0)
    ip_free_seconds = int(row["ip_free_seconds"] or 0)
    carrier_calls = int(row["carrier_calls"] or 0)
    my_ip_offload_ratio_pct = round((ip_free_calls / answered_calls) * 100.0, 2) if answered_calls > 0 else 0.0
    my_estimated_savings_inr = round((ip_free_seconds / 60.0) * 0.35, 4)

    ari_raw = ari_orchestrator.status()
    settings = get_settings()
    return {
        "account_code": acct,
        "trunk_mode": settings.trunk_mode,
        "ari_enabled": bool(ari_raw.get("enabled", False)),
        "ari_connected": bool(ari_raw.get("connected", False)),
        "my_answered_calls": answered_calls,
        "my_ip_free_calls": ip_free_calls,
        "my_ip_free_seconds": ip_free_seconds,
        "my_carrier_calls": carrier_calls,
        "my_ip_offload_ratio_pct": my_ip_offload_ratio_pct,
        "my_estimated_savings_inr": my_estimated_savings_inr,
    }
