"""Gate 5 — Unified JSON/WSS Signaling Gateway (ADR-01, DOC-09 Section 3.1).

Authenticates clients strictly via `Authorization: Bearer <jwt>` upgrade header OR
first JSON frame `{"type": "auth", "token": "<jwt>"}` (never query-string tokens).
Persists unified `call_sessions`, `call_legs`, and `call_detail_records` rows for
direct Call_Helper-to-Call_Helper WebRTC sessions with ₹0.0000 cost.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import logging
import time
from typing import Any
import uuid

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
import jwt

from app.config import get_settings
from app.db import init_pool
from app.path_fsm import insert_path_transition
from app.security import get_current_subscriber

logger = logging.getLogger("callhelper.signaling")

router = APIRouter()

ALLOWED_TYPES = {
    "call_offer",
    "call_answer",
    "ice_candidate",
    "ice_restart",
    "cancel",
    "hangup",
    "telemetry",
    "ping",
}

DISCONNECT_GRACE_SECONDS = 30.0


@dataclass
class ActiveCallSession:
    call_session_id: str
    caller_account: str
    callee_account: str
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    answered_at: datetime | None = None
    grace_tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)

    def other_party(self, account: str) -> str | None:
        if account == self.caller_account:
            return self.callee_account
        if account == self.callee_account:
            return self.caller_account
        return None


class SignalingHub:
    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}
        self._sessions: dict[str, ActiveCallSession] = {}
        self._lock = asyncio.Lock()

    async def register(self, account: str, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.setdefault(account, set()).add(ws)
            # Cancel any pending disconnect grace timer for sessions involving this account
            for sess in self._sessions.values():
                task = sess.grace_tasks.pop(account, None)
                if task and not task.done():
                    task.cancel()

    async def unregister(self, account: str, ws: WebSocket) -> None:
        to_grace: list[str] = []
        async with self._lock:
            sockets = self._connections.get(account)
            if sockets:
                sockets.discard(ws)
                if not sockets:
                    self._connections.pop(account, None)
                    for sid, sess in self._sessions.items():
                        if account in (sess.caller_account, sess.callee_account):
                            to_grace.append(sid)
        for sid in to_grace:
            self._schedule_grace_cleanup(sid, account)

    def _schedule_grace_cleanup(self, call_session_id: str, account: str) -> None:
        async def _expire() -> None:
            try:
                await asyncio.sleep(DISCONNECT_GRACE_SECONDS)
            except asyncio.CancelledError:
                return
            async with self._lock:
                if self._connections.get(account):
                    return
                sess = self._sessions.pop(call_session_id, None)
            if sess is not None:
                disp = "ANSWERED" if sess.answered_at else "FAILED"
                billsec = (
                    max(0, int((datetime.now(timezone.utc) - sess.answered_at).total_seconds()))
                    if sess.answered_at
                    else 0
                )
                _db_finalize_session(call_session_id, disp, billsec)
                other = sess.other_party(account)
                if other:
                    await self.send_to(
                        other,
                        {
                            "type": "hangup",
                            "version": 1,
                            "call_session_id": call_session_id,
                            "from_peer_id": account,
                            "to_peer_id": other,
                            "ts": int(time.time()),
                            "payload": {"reason": "peer_disconnect_timeout"},
                        },
                    )

        sess = self._sessions.get(call_session_id)
        if sess is not None:
            prev = sess.grace_tasks.pop(account, None)
            if prev and not prev.done():
                prev.cancel()
            sess.grace_tasks[account] = asyncio.create_task(_expire())

    def connection_count(self, account: str) -> int:
        return len(self._connections.get(account, ()))

    async def send_to(self, account: str, message: dict[str, Any]) -> int:
        sockets = list(self._connections.get(account, ()))
        delivered = 0
        for ws in sockets:
            try:
                await ws.send_json(message)
                delivered += 1
            except Exception:
                pass
        return delivered

    async def create_session(self, call_session_id: str, caller: str, callee: str) -> ActiveCallSession:
        sess = ActiveCallSession(
            call_session_id=call_session_id,
            caller_account=caller,
            callee_account=callee,
        )
        async with self._lock:
            self._sessions[call_session_id] = sess
        return sess

    async def get_session(self, call_session_id: str) -> ActiveCallSession | None:
        async with self._lock:
            return self._sessions.get(call_session_id)

    async def pop_session(self, call_session_id: str) -> ActiveCallSession | None:
        async with self._lock:
            sess = self._sessions.pop(call_session_id, None)
        if sess is not None:
            for t in sess.grace_tasks.values():
                if not t.done():
                    t.cancel()
            sess.grace_tasks.clear()
        return sess


hub = SignalingHub()


def _build_ice_servers(account_code: str, client_host: str | None) -> list[dict[str, Any]]:
    settings = get_settings()
    ws_host = (client_host or "localhost").split(":")[0].strip() or "localhost"
    ice_host = (
        settings.external_media_ip
        if ws_host in ("localhost", "127.0.0.1") and settings.external_media_ip not in ("", "127.0.0.1")
        else ws_host
    )
    turn_username = f"{int(time.time()) + 3600}:{account_code}"
    turn_credential = ""
    if settings.turn_auth_secret:
        digest = hmac.new(
            settings.turn_auth_secret.encode("utf-8"),
            turn_username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
        turn_credential = base64.b64encode(digest).decode("ascii")

    servers: list[dict[str, Any]] = [{"urls": f"stun:{ice_host}:3478"}]
    if turn_credential:
        servers.extend(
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
        )
    return servers


def _verify_jwt_account(token: str) -> str | None:
    if not token:
        return None
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError:
        return None
    sub_id = payload.get("sub")
    if not sub_id:
        return None
    try:
        pool = init_pool()
        with pool.connection() as conn:
            row = conn.execute(
                "SELECT account_code FROM subscribers WHERE id = %s AND is_active = TRUE",
                (sub_id,),
            ).fetchone()
            return str(row["account_code"]) if row else None
    except Exception:
        return None


def _safe_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def _cdr_disposition(disp: str) -> str:
    if disp in ("ROUTED", "ANSWERED", "NO_ANSWER", "BUSY", "FAILED"):
        return disp
    if disp in ("NOANSWER",):
        return "NO_ANSWER"
    return "FAILED"


def _db_create_session(call_session_id: str, caller: str, callee: str, orig_ip: str | None) -> None:
    leg_id = f"leg_{uuid.uuid4().hex[:16]}"
    safe_ip = _safe_ip(orig_ip)
    try:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO call_sessions (
                        call_session_id, caller_account, callee_account,
                        signaling_mode, orig_public_ip, disposition
                    )
                    VALUES (%s, %s, %s, 'json_wss', %s, 'ROUTED')
                    ON CONFLICT (call_session_id) DO NOTHING
                    """,
                    (call_session_id, caller, callee, safe_ip),
                )
                conn.execute(
                    """
                    INSERT INTO call_legs (
                        leg_id, call_session_id, leg_type, route_decision,
                        reserved_seconds, billsec, cost_inr, disposition
                    )
                    VALUES (%s, %s, 'ip_webrtc', 'ROUTE_FREE_IP', 0, 0, 0.0000, 'ROUTED')
                    """,
                    (leg_id, call_session_id),
                )
                conn.execute(
                    """
                    INSERT INTO call_detail_records (
                        call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                        route_decision, sip_target, attempted_route, final_route,
                        disposition, cost_per_min_inr, estimated_cost_inr, orig_public_ip
                    )
                    VALUES (%s, %s, %s, %s, %s, 'ROUTE_FREE_IP', %s, 'ROUTE_FREE_IP', 'ROUTE_FREE_IP',
                            'ROUTED', 0.0000, 0.0000, %s)
                    """,
                    (call_session_id, caller, caller, callee, callee, f"json_wss:{callee}", safe_ip),
                )
    except Exception as exc:
        logger.warning("SIGNAL_DB_CREATE_ERR session=%s err=%s", call_session_id, exc)


def _db_mark_answered(call_session_id: str) -> None:
    try:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "UPDATE call_sessions SET answered_at = COALESCE(answered_at, NOW()) WHERE call_session_id = %s",
                    (call_session_id,),
                )
    except Exception as exc:
        logger.warning("SIGNAL_DB_ANSWER_ERR session=%s err=%s", call_session_id, exc)


def _db_finalize_session(call_session_id: str, disposition: str, billsec: int) -> None:
    cdr_disp = _cdr_disposition(disposition)
    try:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE call_sessions
                    SET disposition = %s, ended_at = COALESCE(ended_at, NOW())
                    WHERE call_session_id = %s
                    """,
                    (disposition, call_session_id),
                )
                conn.execute(
                    """
                    UPDATE call_legs
                    SET disposition = %s, billsec = %s, cost_inr = 0.0000
                    WHERE call_session_id = %s
                    """,
                    (disposition, max(0, billsec), call_session_id),
                )
                conn.execute(
                    """
                    UPDATE call_detail_records
                    SET disposition = %s,
                        billsec = %s,
                        duration_sec = GREATEST(duration_sec, %s),
                        ended_at = COALESCE(ended_at, NOW()),
                        estimated_cost_inr = 0.0000
                    WHERE call_id = %s
                    """,
                    (cdr_disp, max(0, billsec), max(0, billsec), call_session_id),
                )
    except Exception as exc:
        logger.warning("SIGNAL_DB_FINALIZE_ERR session=%s err=%s", call_session_id, exc)


def _extract_ws_peer_ip(ws: WebSocket) -> str | None:
    peer = ws.client.host if ws.client else None
    settings = get_settings()
    provided_secret = ws.headers.get("x-proxy-secret", "")
    if (
        peer in settings.trusted_proxies
        and settings.proxy_shared_secret
        and provided_secret
        and hmac.compare_digest(provided_secret, settings.proxy_shared_secret)
    ):
        xff = ws.headers.get("x-forwarded-for", "")
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            for hop in reversed(hops):
                if hop not in settings.trusted_proxies:
                    return hop
    return peer


@router.get("/api/v1/signal/online")
def signal_online_status(sub: dict[str, Any] = Depends(get_current_subscriber)) -> dict[str, Any]:
    acct = sub["account_code"]
    return {
        "account_code": acct,
        "connected_sockets": hub.connection_count(acct),
    }


@router.websocket("/api/v1/ws/signal")
async def signaling_websocket(ws: WebSocket) -> None:
    await ws.accept()
    # Reject query-string tokens strictly
    if "token" in ws.query_params or "jwt" in ws.query_params:
        await ws.close(code=4401, reason="Query-string auth forbidden")
        return

    account: str | None = None
    auth_hdr = ws.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        account = _verify_jwt_account(auth_hdr[7:].strip())

    if account is None:
        try:
            first_msg = await asyncio.wait_for(ws.receive_json(), timeout=5.0)
        except Exception:
            await ws.close(code=4401, reason="Auth timeout")
            return
        if not isinstance(first_msg, dict) or first_msg.get("type") != "auth":
            await ws.close(code=4401, reason="Auth required")
            return
        account = _verify_jwt_account(str(first_msg.get("token") or "").strip())

    if not account:
        await ws.close(code=4401, reason="Invalid or expired token")
        return

    client_host = ws.headers.get("host", "localhost")
    peer_ip = _extract_ws_peer_ip(ws)
    await hub.register(account, ws)
    logger.info("SIGNAL_CONNECTED account=%s sockets=%d", account, hub.connection_count(account))

    await ws.send_json(
        {
            "type": "registered",
            "version": 1,
            "account_code": account,
            "peer_id": account,
            "ice_servers": _build_ice_servers(account, client_host),
            "ts": int(time.time()),
        }
    )

    try:
        while True:
            raw = await ws.receive_json()
            if not isinstance(raw, dict):
                await ws.send_json({"type": "error", "code": "INVALID_ENVELOPE"})
                continue
            msg_type = str(raw.get("type") or "")
            if msg_type not in ALLOWED_TYPES:
                await ws.send_json({"type": "error", "code": "UNSUPPORTED_TYPE", "detail": msg_type})
                continue
            if raw.get("version", 1) != 1:
                await ws.send_json({"type": "error", "code": "UNSUPPORTED_VERSION"})
                continue

            now_ts = int(time.time())
            payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}

            if msg_type == "ping":
                await ws.send_json({"type": "pong", "version": 1, "ts": now_ts})
                continue

            if msg_type == "telemetry":
                logger.info(
                    "SIGNAL_TELEMETRY account=%s session=%s path=%s rtt_ms=%s loss_pct=%s",
                    account,
                    raw.get("call_session_id", ""),
                    payload.get("path_tier", ""),
                    payload.get("rtt_ms", ""),
                    payload.get("loss_pct", ""),
                )
                tr = payload.get("transition")
                if isinstance(tr, dict) and tr.get("from_path") and tr.get("to_path"):
                    try:
                        pool = init_pool()
                        with pool.connection() as conn:
                            with conn.transaction():
                                insert_path_transition(
                                    conn,
                                    call_session_id=str(raw.get("call_session_id") or "signal-ws"),
                                    account_code=account,
                                    from_path=str(tr["from_path"]),
                                    to_path=str(tr["to_path"]),
                                    fsm_state=str(tr.get("fsm_state") or "HEALTHY"),
                                    trigger_metric=str(tr.get("trigger_metric") or "telemetry_event"),
                                    score_snapshot=tr.get("score_snapshot") if isinstance(tr.get("score_snapshot"), dict) else {},
                                    transition_ms=int(tr.get("transition_ms") or 0),
                                )
                    except Exception as exc:
                        logger.warning("SIGNAL_TRANSITION_PERSIST_ERR err=%s", exc)
                continue

            if msg_type == "call_offer":
                to_peer = str(raw.get("to_peer_id") or "").strip()
                sdp = str(payload.get("sdp") or "")
                if not to_peer or not sdp:
                    await ws.send_json({"type": "error", "code": "INVALID_OFFER"})
                    continue
                session_id = str(raw.get("call_session_id") or "").strip() or f"cs_{uuid.uuid4().hex[:16]}"
                _db_create_session(session_id, account, to_peer, peer_ip)
                delivered = await hub.send_to(
                    to_peer,
                    {
                        "type": "call_offer",
                        "version": 1,
                        "call_session_id": session_id,
                        "from_peer_id": account,
                        "to_peer_id": to_peer,
                        "nonce": raw.get("nonce", ""),
                        "ts": now_ts,
                        "payload": payload,
                    },
                )
                if delivered == 0:
                    _db_finalize_session(session_id, "NOANSWER", 0)
                    await ws.send_json(
                        {
                            "type": "peer_offline",
                            "version": 1,
                            "call_session_id": session_id,
                            "to_peer_id": to_peer,
                            "fallback_recommended": "sip_or_failover",
                            "ts": now_ts,
                        }
                    )
                    continue
                await hub.create_session(session_id, account, to_peer)
                await ws.send_json(
                    {
                        "type": "ringing",
                        "version": 1,
                        "call_session_id": session_id,
                        "to_peer_id": to_peer,
                        "ts": now_ts,
                    }
                )
                continue

            session_id = str(raw.get("call_session_id") or "").strip()
            sess = await hub.get_session(session_id)
            if sess is None:
                await ws.send_json({"type": "error", "code": "UNKNOWN_SESSION", "call_session_id": session_id})
                continue

            other = sess.other_party(account)
            if other is None:
                await ws.send_json({"type": "error", "code": "FORBIDDEN_SESSION", "call_session_id": session_id})
                continue

            if msg_type == "call_answer":
                if account != sess.callee_account:
                    await ws.send_json({"type": "error", "code": "FORBIDDEN_SESSION", "call_session_id": session_id})
                    continue
                sess.answered_at = datetime.now(timezone.utc)
                _db_mark_answered(session_id)
                await hub.send_to(
                    sess.caller_account,
                    {
                        "type": "call_answer",
                        "version": 1,
                        "call_session_id": session_id,
                        "from_peer_id": account,
                        "to_peer_id": sess.caller_account,
                        "ts": now_ts,
                        "payload": payload,
                    },
                )
                continue

            if msg_type == "cancel":
                if account != sess.caller_account:
                    await ws.send_json({"type": "error", "code": "FORBIDDEN_SESSION", "call_session_id": session_id})
                    continue
                await hub.pop_session(session_id)
                _db_finalize_session(session_id, "CANCELLED", 0)
                await hub.send_to(
                    sess.callee_account,
                    {
                        "type": "cancel",
                        "version": 1,
                        "call_session_id": session_id,
                        "from_peer_id": account,
                        "to_peer_id": sess.callee_account,
                        "ts": now_ts,
                        "payload": payload,
                    },
                )
                continue

            if msg_type in ("ice_candidate", "ice_restart"):
                await hub.send_to(
                    other,
                    {
                        "type": msg_type,
                        "version": 1,
                        "call_session_id": session_id,
                        "from_peer_id": account,
                        "to_peer_id": other,
                        "ts": now_ts,
                        "payload": payload,
                    },
                )
                continue

            if msg_type == "hangup":
                popped = await hub.pop_session(session_id)
                if popped is not None:
                    if popped.answered_at is not None:
                        disp = "ANSWERED"
                        billsec = max(0, int((datetime.now(timezone.utc) - popped.answered_at).total_seconds()))
                    else:
                        disp = "CANCELLED"
                        billsec = 0
                    _db_finalize_session(session_id, disp, billsec)
                await hub.send_to(
                    other,
                    {
                        "type": "hangup",
                        "version": 1,
                        "call_session_id": session_id,
                        "from_peer_id": account,
                        "to_peer_id": other,
                        "ts": now_ts,
                        "payload": payload,
                    },
                )
                continue
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unregister(account, ws)
        logger.info("SIGNAL_DISCONNECTED account=%s sockets=%d", account, hub.connection_count(account))
