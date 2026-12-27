"""Gate 8 — Production Asterisk 22 ARI Stasis Active-Call Continuity Orchestrator (DEF-13).

Keeps Caller `legA` alive inside an Asterisk ARI mixing bridge when the active IP `legB`
dies permanently (RTP silence >= ARI_RTP_SILENCE_MS or abnormal ChannelDestroyed cause != 16),
plays comfort/hold tone (G.711) or sends JSON/WSS `continuity_status` (Opus ARM64 safe),
originates the authorized backup leg `legC`, bridges it into the exact same call, and writes
split-leg CDR/CEL accounting (`ip_webrtc` = ₹0.0000, `pstn_fallback` = pro-rata carrier only).

Honest UX: UI labels this "Backup line connected" — NEVER "seamless handover".
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import logging
import time
from typing import Any
from urllib import parse as url_parse
import uuid

import httpx
from psycopg.types.json import Jsonb
import websockets

from app.config import get_settings
from app.db import init_pool
from app.numbering import normalize_number
from app.path_fsm import insert_path_transition
from app.router_logic import (
    complete_cdr,
    get_daily_real_pstn_used_seconds,
    get_pstn_allowlist,
    normalize_ip_address,
    record_failover,
)
from app.signaling_ws import hub

logger = logging.getLogger("callhelper.ari_continuity")

APP_NAME = "callhelper-continuity"


def compute_split_leg_cost(
    ip_billsec: int,
    carrier_billsec: int,
    carrier_rate_per_min: Decimal,
) -> dict[str, Any]:
    """Pure split-leg cost helper: IP leg is strictly ₹0.0000; carrier leg is pro-rata."""
    ip_sec = max(0, int(ip_billsec))
    car_sec = max(0, int(carrier_billsec))
    rate = Decimal(str(carrier_rate_per_min)).quantize(Decimal("0.0001"))
    ip_cost = Decimal("0.0000")
    carrier_cost = (
        (rate * Decimal(car_sec) / Decimal(60)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if car_sec > 0
        else Decimal("0.0000")
    )
    return {
        "ip_billsec": ip_sec,
        "carrier_billsec": car_sec,
        "total_billsec": ip_sec + car_sec,
        "ip_cost_inr": ip_cost,
        "carrier_cost_inr": carrier_cost,
        "total_cost_inr": carrier_cost,
    }


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _elapsed_sec(start: datetime | None, end: datetime | None) -> int:
    if start is None or end is None:
        return 0
    return max(0, int((end - start).total_seconds()))


@dataclass
class ContinuityCall:
    call_id: str
    call_session_id: str
    caller_account: str
    callee_account: str
    resolved_cli: str
    fallback_number: str
    fallback_dial: str
    max_call_seconds: int
    bridge_id: str = ""
    leg_a_id: str = ""
    leg_b_id: str = ""
    leg_c_id: str = ""
    leg_a_codec: str = ""
    orig_public_ip: str | None = None
    term_public_ip: str | None = None
    ip_leg_id: str = ""
    carrier_leg_id: str = ""
    created_at: datetime = field(default_factory=_now_utc)
    ip_answered_at: datetime | None = None
    ip_ended_at: datetime | None = None
    carrier_answered_at: datetime | None = None
    carrier_ended_at: datetime | None = None
    rescue_started_at: datetime | None = None
    rescue_reason: str = ""
    rescue_trigger: str = ""
    rescue_ms: int | None = None
    rescuing: bool = False
    rescued: bool = False
    finalized: bool = False
    leg_a_answered: bool = False
    last_cause: int = 16
    playback_id: str = ""
    rtp_monitor_task: asyncio.Task[None] | None = None
    cutoff_task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class AriContinuityOrchestrator:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._connected = False
        self._calls: dict[str, ContinuityCall] = {}
        self._chan_to_call: dict[str, tuple[str, str]] = {}  # channel_id -> (call_id, role)
        self._total_rescues = 0
        self._total_sessions = 0
        self._last_error = ""
        self._http: httpx.AsyncClient | None = None
        self._reachable_contacts: dict[str, set[str]] = {}
        self._endpoint_contact_ips: dict[str, str] = {}
        self._observed_endpoints: set[str] = set()

    @property
    def is_connected(self) -> bool:
        return self._connected

    def is_endpoint_online(self, endpoint: str) -> bool | None:
        if not self._connected or endpoint not in self._observed_endpoints:
            return None
        return len(self._reachable_contacts.get(endpoint, ())) > 0

    def get_endpoint_contact_ip(self, endpoint: str) -> str | None:
        if not self._connected:
            return None
        return self._endpoint_contact_ips.get(endpoint)

    def _on_contact_status_change(self, ev: dict[str, Any]) -> None:
        res = str((ev.get("endpoint") or {}).get("resource") or "")
        ci = ev.get("contact_info") or {}
        uri = str(ci.get("uri") or "")
        cstatus = str(ci.get("contact_status") or "")
        if not res or not uri:
            return
        self._observed_endpoints.add(res)
        bucket = self._reachable_contacts.setdefault(res, set())
        if cstatus in ("Created", "Reachable", "NonQualified", "Updated"):
            bucket.add(uri)
            ip = normalize_ip_address(ci.get("via_addr"))
            if not ip and "@" in uri:
                host = uri.split("@", 1)[1].split(";", 1)[0].rstrip(">")
                ip = normalize_ip_address(host)
            if ip:
                self._endpoint_contact_ips[res] = ip
        elif cstatus in ("Removed", "Unreachable"):
            bucket.discard(uri)
            if not bucket:
                self._endpoint_contact_ips.pop(res, None)

    def status(self) -> dict[str, Any]:
        settings = get_settings()
        return {
            "enabled": settings.ari_continuity_enabled,
            "connected": self._connected,
            "app_name": APP_NAME,
            "rtp_silence_ms": settings.ari_rtp_silence_ms,
            "active_calls": len(self._calls),
            "total_sessions": self._total_sessions,
            "total_rescues": self._total_rescues,
            "reachable_contacts": {k: len(v) for k, v in self._reachable_contacts.items() if v},
            "last_error": self._last_error,
        }

    def start(self) -> None:
        settings = get_settings()
        if not settings.ari_continuity_enabled or not settings.asterisk_ari_url:
            return
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop(), name="ari-continuity")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._connected = False
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        settings = get_settings()
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=settings.asterisk_ari_url,
                auth=(settings.asterisk_ari_user, settings.asterisk_ari_pass),
                timeout=5.0,
            )
        return self._http

    def _ws_url(self) -> str:
        settings = get_settings()
        base = settings.asterisk_ari_url
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://") :]
        else:
            ws_base = "ws://" + base
        api_key = url_parse.quote(f"{settings.asterisk_ari_user}:{settings.asterisk_ari_pass}", safe=":")
        return f"{ws_base}/ari/events?app={APP_NAME}&api_key={api_key}"

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                ws_url = self._ws_url()
                async with websockets.connect(ws_url, ping_interval=20, ping_timeout=20) as ws:
                    self._connected = True
                    self._last_error = ""
                    self._reachable_contacts.clear()
                    self._endpoint_contact_ips.clear()
                    self._observed_endpoints.clear()
                    with suppress(Exception):
                        await self._client().post(
                            f"/ari/applications/{APP_NAME}/subscription",
                            params={"eventSource": "endpoint:PJSIP"},
                        )
                    logger.info("ARI_CONTINUITY_CONNECTED app=%s", APP_NAME)
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        try:
                            ev = json.loads(raw)
                        except Exception:
                            continue
                        asyncio.create_task(self._dispatch_event(ev))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)[:200]
                logger.warning("ARI_CONTINUITY_DISCONNECTED err=%s", self._last_error)
                await asyncio.sleep(2.0)
        self._connected = False

    async def trigger_rescue_by_call_id(
        self,
        call_id: str,
        reason: str = "MIDCALL_API_RESCUE",
    ) -> dict[str, Any]:
        call = self._calls.get(call_id)
        if call is None:
            return {"ok": False, "error": "Call not active in ARI continuity orchestrator"}
        await self._trigger_rescue(call, reason=reason, trigger_metric="internal_api_trigger")
        return {
            "ok": True,
            "call_id": call.call_id,
            "rescuing": call.rescuing,
            "rescued": call.rescued,
        }

    # -------------------- DB Helpers (best-effort, off-loop safe) --------------------

    def _cel(
        self,
        call_session_id: str,
        event_type: str,
        *,
        channel_id: str | None = None,
        bridge_id: str | None = None,
        cause: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO call_cel_events (call_session_id, event_type, channel_id, bridge_id, cause, detail)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (call_session_id, event_type, channel_id, bridge_id, cause, Jsonb(detail or {})),
                    )
        except Exception as exc:
            logger.warning("CEL insert failed event=%s err=%s", event_type, exc)

    def _db_start_session(self, call: ContinuityCall) -> None:
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO call_sessions (
                            call_session_id, caller_account, callee_account, signaling_mode,
                            orig_public_ip, disposition
                        )
                        VALUES (%s, %s, %s, 'ari_stasis', %s::inet, 'ROUTED')
                        ON CONFLICT (call_session_id) DO NOTHING
                        """,
                        (call.call_session_id, call.caller_account, call.callee_account, call.orig_public_ip),
                    )
        except Exception as exc:
            logger.warning("call_sessions start failed err=%s", exc)

    def _db_create_leg(
        self,
        call: ContinuityCall,
        *,
        leg_id: str,
        leg_type: str,
        channel_id: str,
        route_decision: str,
        disposition: str = "ANSWERED",
        meta: dict[str, Any] | None = None,
    ) -> None:
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO call_legs (
                            leg_id, call_session_id, leg_type, channel_id,
                            route_decision, disposition, answered_at, metadata
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, NOW(), %s)
                        ON CONFLICT (leg_id) DO NOTHING
                        """,
                        (leg_id, call.call_session_id, leg_type, channel_id, route_decision, disposition, Jsonb(meta or {})),
                    )
                    conn.execute(
                        "UPDATE call_sessions SET answered_at = COALESCE(answered_at, NOW()) WHERE call_session_id = %s",
                        (call.call_session_id,),
                    )
        except Exception as exc:
            logger.warning("call_legs create failed leg=%s err=%s", leg_id, exc)

    def _db_close_ip_leg(self, call: ContinuityCall, ip_billsec: int, disposition: str, cause: int | None = None) -> None:
        if not call.ip_leg_id:
            return
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        UPDATE call_legs
                        SET billsec = %s, cost_inr = 0.0000, disposition = %s,
                            hangup_cause = COALESCE(%s, hangup_cause), ended_at = COALESCE(ended_at, NOW())
                        WHERE leg_id = %s
                        """,
                        (max(0, ip_billsec), disposition, cause, call.ip_leg_id),
                    )
        except Exception as exc:
            logger.warning("call_legs close ip failed err=%s", exc)

    def _db_record_rescue_bridged(self, call: ContinuityCall) -> None:
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    updated = record_failover(
                        conn,
                        call.call_id,
                        call.rescue_reason or "MIDCALL_IP_LOSS_ARI_RESCUE",
                        call.fallback_number,
                        call.fallback_dial,
                        term_public_ip=call.term_public_ip,
                    )
                    if updated is not None:
                        ip_sec = _elapsed_sec(call.ip_answered_at, call.ip_ended_at)
                        is_midcall_rescue = call.ip_answered_at is not None
                        patch_meta: dict[str, Any] = {
                            "ari_rescued": is_midcall_rescue,
                            "call_session_id": call.call_session_id,
                            "ip_billsec": ip_sec,
                            "rescue_ms": call.rescue_ms or 0,
                        }
                        if is_midcall_rescue:
                            patch_meta["label"] = "Backup line connected"
                        conn.execute(
                            """
                            UPDATE call_detail_records
                            SET failover_ms = %s,
                                metadata = COALESCE(metadata, '{}'::jsonb) || %s::jsonb
                            WHERE id = %s
                            """,
                            (
                                call.rescue_ms or 0,
                                json.dumps(patch_meta),
                                updated["id"],
                            ),
                        )
                    insert_path_transition(
                        conn,
                        call_session_id=call.call_session_id,
                        account_code=call.caller_account,
                        from_path="direct_ip",
                        to_path="authorized_pstn",
                        fsm_state="ARI_RESCUE",
                        trigger_metric=call.rescue_trigger or call.rescue_reason,
                        score_snapshot={"bridge_id": call.bridge_id, "fallback": call.fallback_number},
                        transition_ms=call.rescue_ms or 0,
                        outcome="RESCUED",
                    )
        except Exception as exc:
            logger.warning("DB record rescue failed call_id=%s err=%s", call.call_id, exc)

    def _db_check_real_pstn_allowed(self, call: ContinuityCall) -> tuple[bool, str]:
        settings = get_settings()
        norm = normalize_number(call.fallback_number)
        if norm not in get_pstn_allowlist():
            return False, "PSTN_NUMBER_NOT_ALLOWLISTED"
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(hashtext('real_pstn_daily_budget'))")
                    used_sec = get_daily_real_pstn_used_seconds(
                        conn,
                        include_reserved=True,
                        default_reserve_sec=settings.pstn_max_call_seconds,
                    )
                    if used_sec >= settings.pstn_daily_budget_minutes * 60:
                        return False, "PSTN_DAILY_BUDGET_EXCEEDED"
            return True, ""
        except Exception as exc:
            logger.warning("PSTN budget check failed: %s", exc)
            return False, "PSTN_BUDGET_CHECK_ERROR"

    def _db_finalize(self, call: ContinuityCall, disposition: str, duration_sec: int, cost_info: dict[str, Any]) -> None:
        try:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    if call.ip_leg_id:
                        conn.execute(
                            """
                            UPDATE call_legs
                            SET billsec = %s, cost_inr = 0.0000,
                                disposition = CASE WHEN disposition = 'ROUTED' THEN 'ANSWERED' ELSE disposition END,
                                ended_at = COALESCE(ended_at, NOW())
                            WHERE leg_id = %s
                            """,
                            (cost_info["ip_billsec"], call.ip_leg_id),
                        )
                    if call.carrier_leg_id:
                        conn.execute(
                            """
                            UPDATE call_legs
                            SET billsec = %s, cost_inr = %s,
                                ended_at = COALESCE(ended_at, NOW())
                            WHERE leg_id = %s
                            """,
                            (cost_info["carrier_billsec"], cost_info["carrier_cost_inr"], call.carrier_leg_id),
                        )
                    conn.execute(
                        """
                        UPDATE call_sessions
                        SET ended_at = NOW(),
                            disposition = %s,
                            orig_public_ip = COALESCE(%s::inet, orig_public_ip),
                            term_public_ip = COALESCE(%s::inet, term_public_ip)
                        WHERE call_session_id = %s
                        """,
                        (disposition, call.orig_public_ip, call.term_public_ip, call.call_session_id),
                    )
                    is_midcall_rescue = bool(call.rescued and call.ip_answered_at is not None)
                    extra_meta = {
                        "call_session_id": call.call_session_id,
                        "ari_rescued": is_midcall_rescue,
                        "ip_billsec": cost_info["ip_billsec"],
                        "carrier_billsec": cost_info["carrier_billsec"],
                        "rescue_ms": call.rescue_ms,
                    }
                    if is_midcall_rescue:
                        extra_meta["label"] = "Backup line connected"
                    complete_cdr(
                        conn,
                        call.call_id,
                        disposition,
                        duration_sec,
                        cost_info["total_billsec"],
                        carrier_billsec_override=cost_info["carrier_billsec"] if call.rescued else None,
                        extra_metadata=extra_meta,
                        orig_public_ip=call.orig_public_ip,
                        term_public_ip=call.term_public_ip,
                    )
        except Exception as exc:
            logger.warning("DB finalize failed call_id=%s err=%s", call.call_id, exc)

    # -------------------- ARI REST Helpers --------------------

    async def _ari_get_var(self, channel_id: str, variable: str) -> str:
        try:
            r = await self._client().get(f"/ari/channels/{channel_id}/variable", params={"variable": variable})
            if r.status_code == 200:
                return str(r.json().get("value") or "")
        except Exception:
            pass
        return ""

    async def _ari_delete_channel(self, channel_id: str) -> None:
        if not channel_id:
            return
        with suppress(Exception):
            await self._client().delete(f"/ari/channels/{channel_id}")

    async def _ari_delete_bridge(self, bridge_id: str) -> None:
        if not bridge_id:
            return
        with suppress(Exception):
            await self._client().delete(f"/ari/bridges/{bridge_id}")

    # -------------------- Event Handlers --------------------

    async def _dispatch_event(self, ev: dict[str, Any]) -> None:
        etype = ev.get("type", "")
        if etype == "ContactStatusChange":
            self._on_contact_status_change(ev)
        elif etype == "StasisStart":
            await self._on_stasis_start(ev)
        elif etype == "ChannelDestroyed":
            await self._on_channel_destroyed(ev)
        elif etype == "StasisEnd":
            # Dialplan-entered legA leaves Stasis on SIP BYE / hangup without always emitting
            # ChannelDestroyed to the app. Never treat legB/legC StasisEnd as cause=16,
            # because ARI-originated legB/legC emit ChannelDestroyed with real Q.850 cause.
            ch = ev.get("channel") or {}
            cid = ch.get("id", "")
            mapping = self._chan_to_call.get(cid)
            if mapping and mapping[1] == "legA":
                await self._on_channel_destroyed(ev)

    async def _on_stasis_start(self, ev: dict[str, Any]) -> None:
        args = ev.get("args") or []
        ch = ev.get("channel") or {}
        chan_id = ch.get("id", "")
        if not args or not chan_id:
            return
        role = args[0]
        if role == "legA":
            await self._handle_lega_start(ch, args)
        elif role == "legB":
            await self._handle_legb_start(ch, args)
        elif role == "legC":
            await self._handle_legc_start(ch, args)

    async def _handle_lega_start(self, ch: dict[str, Any], args: list[str]) -> None:
        # Stasis(callhelper-continuity,legA,call_id,dial_target,fallback_num,fallback_dial,resolved_cli,max_call_secs[,caller_override])
        chan_id = ch["id"]
        call_id = args[1] if len(args) > 1 and args[1] else f"ari-{uuid.uuid4().hex[:12]}"
        dial_target = args[2] if len(args) > 2 else ""
        fallback_num = args[3] if len(args) > 3 else ""
        fallback_dial = args[4] if len(args) > 4 else ""
        resolved_cli = args[5] if len(args) > 5 else ""
        try:
            max_secs = int(args[6]) if len(args) > 6 and args[6] else get_settings().pstn_max_call_seconds
        except ValueError:
            max_secs = get_settings().pstn_max_call_seconds

        caller_acct = (args[7] if len(args) > 7 and args[7] else "") or ((ch.get("caller") or {}).get("number") or "unknown")
        if caller_acct == resolved_cli or caller_acct.startswith("+"):
            # Resolve actual subscriber account_code from CDR if possible
            try:
                pool = init_pool()
                with pool.connection() as conn:
                    r = conn.execute(
                        "SELECT caller_account FROM call_detail_records WHERE call_id = %s ORDER BY id DESC LIMIT 1",
                        (call_id,),
                    ).fetchone()
                    if r and r["caller_account"]:
                        caller_acct = str(r["caller_account"])
            except Exception:
                pass

        session_id = f"cs_ari_{uuid.uuid4().hex[:12]}"
        codec = await self._ari_get_var(chan_id, "CHANNEL(audionativeformat)")
        is_pjsip = str(ch.get("name") or "").startswith("PJSIP/")
        raw_src_ip = ""
        if is_pjsip:
            raw_src_ip = await self._ari_get_var(chan_id, "PJSIP_HEADER(read,X-CallHelper-Source-IP)")
            if not raw_src_ip:
                raw_src_ip = await self._ari_get_var(chan_id, "CHANNEL(pjsip,remote_addr)")
        orig_ip = normalize_ip_address(raw_src_ip)

        call = ContinuityCall(
            call_id=call_id,
            call_session_id=session_id,
            caller_account=caller_acct,
            callee_account=dial_target,
            resolved_cli=resolved_cli or caller_acct,
            fallback_number=fallback_num,
            fallback_dial=fallback_dial,
            max_call_seconds=max_secs,
            leg_a_id=chan_id,
            leg_a_codec=codec,
            orig_public_ip=orig_ip,
        )
        self._calls[call_id] = call
        self._chan_to_call[chan_id] = (call_id, "legA")
        self._total_sessions += 1

        await asyncio.to_thread(self._db_start_session, call)
        await asyncio.to_thread(
            self._cel,
            session_id,
            "STASIS_START_LEGA",
            channel_id=chan_id,
            detail={"call_id": call_id, "callee": dial_target, "codec": codec, "fallback": fallback_num},
        )

        # Create mixing bridge
        br_resp = await self._client().post(
            "/ari/bridges",
            params={"type": "mixing", "name": f"ch-{call_id[:16]}"},
        )
        if br_resp.status_code not in (200, 201):
            logger.error("Failed creating ARI bridge call_id=%s status=%d", call_id, br_resp.status_code)
            await self._ari_delete_channel(chan_id)
            await self._finalize_call(call, forced_disp="FAILED")
            return
        call.bridge_id = br_resp.json()["id"]

        # Ring legA unless it is already Up (e.g. automated Local/ test caller)
        if ch.get("state") != "Up":
            with suppress(Exception):
                await self._client().post(f"/ari/channels/{chan_id}/ring")
        else:
            call.leg_a_answered = True

        # Originate legB (supports PJSIP/... and Local/... for isolated tests)
        endpoint = dial_target if "/" in dial_target else f"PJSIP/{dial_target}"
        orig_params: dict[str, Any] = {
            "endpoint": endpoint,
            "app": APP_NAME,
            "appArgs": f"legB,{call_id}",
            "callerId": f"CallHelper <{call.resolved_cli}>",
            "timeout": 6,
        }
        if endpoint.startswith("PJSIP/") and "opus" in (codec or "").lower():
            orig_params["formats"] = "opus"
        orig_resp = await self._client().post(
            "/ari/channels",
            params=orig_params,
        )
        if orig_resp.status_code not in (200, 201):
            logger.warning("legB originate failed call_id=%s status=%d body=%s", call_id, orig_resp.status_code, orig_resp.text[:160])
            await self._trigger_rescue(call, reason="IP_OFFLINE_UNAVAILABLE", trigger_metric=f"originate_http_{orig_resp.status_code}")
            return

        call.leg_b_id = orig_resp.json()["id"]
        self._chan_to_call[call.leg_b_id] = (call_id, "legB")
        logger.info("ARI_LEGB_ORIGINATED call_id=%s session=%s bridge=%s legB=%s codec=%s", call_id, session_id, call.bridge_id, call.leg_b_id, codec)

    async def _handle_legb_start(self, ch: dict[str, Any], args: list[str]) -> None:
        chan_id = ch["id"]
        is_pjsip = str(ch.get("name") or "").startswith("PJSIP/")
        call_id = args[1] if len(args) > 1 else ""
        call = self._calls.get(call_id)
        if call is None or call.finalized or call.rescuing:
            await self._ari_delete_channel(chan_id)
            return

        async with call.lock:
            call.leg_b_id = chan_id
            self._chan_to_call[chan_id] = (call_id, "legB")
            if not call.leg_a_answered:
                with suppress(Exception):
                    await self._client().delete(f"/ari/channels/{call.leg_a_id}/ring")
                ans_resp = await self._client().post(f"/ari/channels/{call.leg_a_id}/answer")
                if ans_resp.status_code in (200, 204):
                    call.leg_a_answered = True
            add_resp = await self._client().post(
                f"/ari/bridges/{call.bridge_id}/addChannel",
                params={"channel": f"{call.leg_a_id},{chan_id}"},
            )
            if add_resp.status_code not in (200, 204):
                logger.error("Failed bridging legA+legB call_id=%s status=%d", call_id, add_resp.status_code)
                await self._finalize_call(call, forced_disp="FAILED")
                return
            codec = await self._ari_get_var(call.leg_a_id, "CHANNEL(audionativeformat)")
            if codec:
                call.leg_a_codec = codec
            if is_pjsip:
                legb_remote = normalize_ip_address(await self._ari_get_var(chan_id, "CHANNEL(pjsip,remote_addr)"))
                if legb_remote:
                    call.term_public_ip = legb_remote
            call.ip_answered_at = _now_utc()
            call.ip_leg_id = f"leg_ip_{uuid.uuid4().hex[:12]}"

        await asyncio.to_thread(
            self._db_create_leg,
            call,
            leg_id=call.ip_leg_id,
            leg_type="ip_webrtc",
            channel_id=chan_id,
            route_decision="ROUTE_FREE_IP",
            disposition="ANSWERED",
            meta={"codec": call.leg_a_codec, "bridge_id": call.bridge_id},
        )
        await asyncio.to_thread(
            self._cel,
            call.call_session_id,
            "BRIDGE_ACTIVE_IP",
            channel_id=chan_id,
            bridge_id=call.bridge_id,
            detail={"leg_a": call.leg_a_id, "codec": call.leg_a_codec},
        )
        call.rtp_monitor_task = asyncio.create_task(self._monitor_legb_rtp(call))
        logger.info("ARI_BRIDGE_ACTIVE_IP call_id=%s bridge=%s legA=%s legB=%s codec=%s", call_id, call.bridge_id, call.leg_a_id, chan_id, call.leg_a_codec)

    async def _monitor_legb_rtp(self, call: ContinuityCall) -> None:
        silence_threshold_ms = get_settings().ari_rtp_silence_ms
        last_rxcount = -1
        last_progress_mono = time.monotonic()
        seen_media = False
        try:
            while not call.finalized and not call.rescuing and not call.rescued:
                await asyncio.sleep(0.5)
                if call.finalized or call.rescuing or call.rescued:
                    break
                r = await self._client().get(f"/ari/channels/{call.leg_b_id}/rtp_statistics")
                if r.status_code != 200:
                    continue
                stats = r.json()
                rxcount = int(stats.get("rxcount") or 0)
                if rxcount > 0:
                    seen_media = True
                if not seen_media:
                    last_progress_mono = time.monotonic()
                    continue
                if rxcount > last_rxcount:
                    last_rxcount = rxcount
                    last_progress_mono = time.monotonic()
                    continue
                silence_ms = int((time.monotonic() - last_progress_mono) * 1000)
                if silence_ms >= silence_threshold_ms:
                    await asyncio.to_thread(
                        self._cel,
                        call.call_session_id,
                        "RTP_SILENCE_DETECTED",
                        channel_id=call.leg_b_id,
                        bridge_id=call.bridge_id,
                        detail={"rxcount": rxcount, "silence_ms": silence_ms},
                    )
                    logger.warning("ARI_RTP_SILENCE call_id=%s legB=%s rx=%d silence_ms=%d", call.call_id, call.leg_b_id, rxcount, silence_ms)
                    await self._trigger_rescue(
                        call,
                        reason="MIDCALL_IP_LOSS_ARI_RESCUE",
                        trigger_metric=f"rtp_silence_ms={silence_ms}>={silence_threshold_ms}",
                    )
                    break
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("RTP monitor error call_id=%s err=%s", call.call_id, exc)

    async def _on_channel_destroyed(self, ev: dict[str, Any]) -> None:
        ch = ev.get("channel") or {}
        chan_id = ch.get("id", "")
        mapping = self._chan_to_call.pop(chan_id, None)
        if not mapping:
            return
        call_id, role = mapping
        call = self._calls.get(call_id)
        if call is None:
            return
        cause = int(ev.get("cause") if ev.get("cause") is not None else 16)

        if role == "legA":
            call.last_cause = cause
            await self._finalize_call(call)
            return

        if role == "legB":
            if call.rescuing or call.rescued or call.finalized:
                return
            if call.ip_answered_at is None:
                # Pre-answer failure / timeout -> instant carrier failover
                reason = "IP_NO_ANSWER_TIMEOUT" if cause in (0, 19) else "IP_OFFLINE_UNAVAILABLE"
                await self._trigger_rescue(call, reason=reason, trigger_metric=f"preanswer_legb_cause={cause}")
                return
            if cause == 16:
                # Normal Clearing — callee intentionally hung up! Do NOT rescue.
                call.ip_ended_at = _now_utc()
                await self._finalize_call(call, forced_disp="ANSWERED")
                return
            # Abnormal drop mid-call -> ARI rescue!
            await asyncio.to_thread(
                self._cel,
                call.call_session_id,
                "ABNORMAL_LEGB_DROP",
                channel_id=chan_id,
                bridge_id=call.bridge_id,
                cause=cause,
            )
            await self._trigger_rescue(
                call,
                reason="MIDCALL_IP_LOSS_ARI_RESCUE",
                trigger_metric=f"abnormal_legb_cause={cause}",
            )
            return

        if role == "legC":
            call.carrier_ended_at = _now_utc()
            call.last_cause = cause
            await self._finalize_call(call)

    async def _trigger_rescue(self, call: ContinuityCall, *, reason: str, trigger_metric: str) -> None:
        async with call.lock:
            if call.rescuing or call.rescued or call.finalized:
                return
            if not call.fallback_dial:
                logger.info("ARI_NO_FALLBACK call_id=%s reason=%s", call.call_id, reason)
                call.ip_ended_at = call.ip_ended_at or _now_utc()
                should_finalize = True
            else:
                call.rescuing = True
                call.rescue_started_at = _now_utc()
                call.rescue_reason = reason
                call.rescue_trigger = trigger_metric
                if call.ip_answered_at is not None and call.ip_ended_at is None:
                    call.ip_ended_at = call.rescue_started_at
                should_finalize = False

        if should_finalize:
            await self._finalize_call(call)
            return

        # Stop RTP monitor (never self-cancel if _trigger_rescue was invoked by the monitor task)
        cur_task = asyncio.current_task()
        if call.rtp_monitor_task and call.rtp_monitor_task is not cur_task and not call.rtp_monitor_task.done():
            call.rtp_monitor_task.cancel()

        # Close IP leg in DB immediately (cost strictly ₹0.0000)
        if call.ip_answered_at is not None:
            ip_sec = _elapsed_sec(call.ip_answered_at, call.ip_ended_at)
            await asyncio.to_thread(self._db_close_ip_leg, call, ip_sec, "RESCUED_DROP")

        # Tear down dead legB
        if call.leg_b_id:
            self._chan_to_call.pop(call.leg_b_id, None)
            await self._ari_delete_channel(call.leg_b_id)

        # Ensure legA is in the bridge if it was already answered (for pre-answer, legA gets added when legC enters)
        is_opus = "opus" in (call.leg_a_codec or "").lower()
        if call.leg_a_answered and not is_opus:
            pb_resp = await self._client().post(f"/ari/bridges/{call.bridge_id}/play", params={"media": "tone:ring"})
            if pb_resp.status_code in (200, 201):
                call.playback_id = str(pb_resp.json().get("id") or "")
                await asyncio.to_thread(
                    self._cel,
                    call.call_session_id,
                    "HOLD_TONE_STARTED",
                    bridge_id=call.bridge_id,
                    detail={"media": "tone:ring", "codec": call.leg_a_codec},
                )
        elif call.leg_a_answered and is_opus:
            # ARM64 Debian lacks codec_opus.so transcoder; avoid slin tone:ring on Opus bridge.
            await asyncio.to_thread(
                self._cel,
                call.call_session_id,
                "HOLD_TONE_CLIENT_FALLBACK",
                bridge_id=call.bridge_id,
                detail={"codec": call.leg_a_codec, "reason": "arm64_no_codec_opus"},
            )
            await hub.send_to(
                call.caller_account,
                {
                    "type": "continuity_status",
                    "version": 1,
                    "call_session_id": call.call_session_id,
                    "call_id": call.call_id,
                    "payload": {"phase": "RESCUING", "label": "Reconnecting via backup line…"},
                },
            )

        # Enforce Phase 9 / Gate 4 PSTN guardrails if rescuing to real-pstn-trunk
        if "@real-pstn-trunk" in call.fallback_dial:
            allowed, block_code = await asyncio.to_thread(self._db_check_real_pstn_allowed, call)
            if not allowed:
                await asyncio.to_thread(
                    self._cel,
                    call.call_session_id,
                    "RESCUE_BLOCKED_PSTN",
                    bridge_id=call.bridge_id,
                    detail={"block_code": block_code},
                )
                await self._finalize_call(call, forced_disp="FAILED")
                return

        legc_dial = call.fallback_dial
        if is_opus and legc_dial.endswith("@kamailio-trunk"):
            legc_dial = legc_dial.replace("@kamailio-trunk", "@kamailio-trunk-opus")

        legc_params: dict[str, Any] = {
            "endpoint": legc_dial,
            "app": APP_NAME,
            "appArgs": f"legC,{call.call_id}",
            "callerId": f"CallHelper {call.resolved_cli} <{call.resolved_cli}>",
            "timeout": 30,
        }
        if legc_dial.startswith("PJSIP/") and is_opus:
            legc_params["formats"] = "opus"
        orig_resp = await self._client().post(
            "/ari/channels",
            params=legc_params,
        )
        if orig_resp.status_code not in (200, 201):
            logger.error("ARI backup originate failed call_id=%s status=%d", call.call_id, orig_resp.status_code)
            await self._finalize_call(call, forced_disp="FAILED")
            return

        call.leg_c_id = orig_resp.json()["id"]
        self._chan_to_call[call.leg_c_id] = (call.call_id, "legC")
        await asyncio.to_thread(
            self._cel,
            call.call_session_id,
            "BACKUP_LEG_ORIGINATED",
            channel_id=call.leg_c_id,
            bridge_id=call.bridge_id,
            detail={"endpoint": legc_dial, "reason": reason, "trigger": trigger_metric},
        )
        logger.info("ARI_BACKUP_ORIGINATED call_id=%s legC=%s endpoint=%s reason=%s", call.call_id, call.leg_c_id, legc_dial, reason)

    async def _handle_legc_start(self, ch: dict[str, Any], args: list[str]) -> None:
        chan_id = ch["id"]
        is_pjsip = str(ch.get("name") or "").startswith("PJSIP/")
        call_id = args[1] if len(args) > 1 else ""
        call = self._calls.get(call_id)
        if call is None or call.finalized:
            await self._ari_delete_channel(chan_id)
            return

        async with call.lock:
            if call.playback_id:
                with suppress(Exception):
                    await self._client().delete(f"/ari/playbacks/{call.playback_id}")
                call.playback_id = ""
            if not call.leg_a_answered:
                with suppress(Exception):
                    await self._client().delete(f"/ari/channels/{call.leg_a_id}/ring")
                ans_resp = await self._client().post(f"/ari/channels/{call.leg_a_id}/answer")
                if ans_resp.status_code in (200, 204):
                    call.leg_a_answered = True
                add_a = await self._client().post(
                    f"/ari/bridges/{call.bridge_id}/addChannel",
                    params={"channel": f"{call.leg_a_id},{chan_id}"},
                )
            else:
                add_a = await self._client().post(
                    f"/ari/bridges/{call.bridge_id}/addChannel",
                    params={"channel": chan_id},
                )
            if add_a.status_code not in (200, 204):
                logger.error("Failed adding legC to bridge call_id=%s status=%d", call_id, add_a.status_code)
                await self._finalize_call(call, forced_disp="FAILED")
                return
            now = _now_utc()
            call.rescued = True
            call.rescuing = False
            call.leg_c_id = chan_id
            if is_pjsip:
                legc_remote = normalize_ip_address(await self._ari_get_var(chan_id, "CHANNEL(pjsip,remote_addr)"))
                if legc_remote:
                    call.term_public_ip = legc_remote
            call.carrier_answered_at = now
            call.rescue_ms = max(0, int((now - (call.rescue_started_at or now)).total_seconds() * 1000))
            call.carrier_leg_id = f"leg_fb_{uuid.uuid4().hex[:12]}"
            self._total_rescues += 1

        await asyncio.to_thread(
            self._db_create_leg,
            call,
            leg_id=call.carrier_leg_id,
            leg_type="pstn_fallback",
            channel_id=chan_id,
            route_decision="ROUTE_FAILOVER_CARRIER",
            disposition="ANSWERED",
            meta={"fallback_number": call.fallback_number, "rescue_ms": call.rescue_ms},
        )
        await asyncio.to_thread(self._db_record_rescue_bridged, call)
        await asyncio.to_thread(
            self._cel,
            call.call_session_id,
            "BACKUP_LEG_BRIDGED",
            channel_id=chan_id,
            bridge_id=call.bridge_id,
            detail={"rescue_ms": call.rescue_ms, "fallback": call.fallback_number},
        )
        await hub.send_to(
            call.caller_account,
            {
                "type": "continuity_status",
                "version": 1,
                "call_session_id": call.call_session_id,
                "call_id": call.call_id,
                "payload": {"phase": "BACKUP_CONNECTED", "label": "Backup line connected", "rescue_ms": call.rescue_ms},
            },
        )
        if "@real-pstn-trunk" in call.fallback_dial and call.max_call_seconds > 0:
            async def _cutoff() -> None:
                await asyncio.sleep(call.max_call_seconds)
                if not call.finalized:
                    await self._ari_delete_channel(call.leg_c_id)
            call.cutoff_task = asyncio.create_task(_cutoff())
        logger.info("ARI_BACKUP_BRIDGED call_id=%s bridge=%s legC=%s rescue_ms=%d", call_id, call.bridge_id, chan_id, call.rescue_ms or 0)

    async def _finalize_call(self, call: ContinuityCall, forced_disp: str | None = None) -> None:
        async with call.lock:
            if call.finalized:
                return
            call.finalized = True

        if call.rtp_monitor_task and not call.rtp_monitor_task.done():
            call.rtp_monitor_task.cancel()
        if call.cutoff_task and not call.cutoff_task.done():
            call.cutoff_task.cancel()

        now = _now_utc()
        if call.ip_answered_at is not None and call.ip_ended_at is None:
            call.ip_ended_at = now
        if call.carrier_answered_at is not None and call.carrier_ended_at is None:
            call.carrier_ended_at = now

        ip_sec = _elapsed_sec(call.ip_answered_at, call.ip_ended_at)
        car_sec = _elapsed_sec(call.carrier_answered_at, call.carrier_ended_at)
        duration_sec = _elapsed_sec(call.created_at, now)
        cost_info = compute_split_leg_cost(ip_sec, car_sec, get_settings().mock_carrier_rate_per_min_inr)

        if forced_disp:
            disp = forced_disp
        elif call.ip_answered_at is not None or call.carrier_answered_at is not None:
            disp = "ANSWERED"
        elif call.last_cause == 17:
            disp = "BUSY"
        elif call.last_cause == 19:
            disp = "NO_ANSWER"
        else:
            disp = "FAILED"

        # Clean up Asterisk resources so zero zombie channels remain
        if call.playback_id:
            with suppress(Exception):
                await self._client().delete(f"/ari/playbacks/{call.playback_id}")
        for cid in (call.leg_b_id, call.leg_c_id, call.leg_a_id):
            if cid:
                self._chan_to_call.pop(cid, None)
                await self._ari_delete_channel(cid)
        await self._ari_delete_bridge(call.bridge_id)
        self._calls.pop(call.call_id, None)

        await asyncio.to_thread(self._db_finalize, call, disp, duration_sec, cost_info)
        await asyncio.to_thread(
            self._cel,
            call.call_session_id,
            "CALL_FINALIZED",
            bridge_id=call.bridge_id,
            cause=call.last_cause,
            detail={
                "disposition": disp,
                "rescued": call.rescued,
                "ip_billsec": cost_info["ip_billsec"],
                "carrier_billsec": cost_info["carrier_billsec"],
                "carrier_cost_inr": str(cost_info["carrier_cost_inr"]),
            },
        )
        logger.info(
            "ARI_CALL_FINALIZED call_id=%s disp=%s rescued=%s ip_s=%d car_s=%d cost_inr=%s",
            call.call_id,
            disp,
            call.rescued,
            cost_info["ip_billsec"],
            cost_info["carrier_billsec"],
            cost_info["carrier_cost_inr"],
        )


ari_orchestrator = AriContinuityOrchestrator()
