"""Private ENUM lookup, Smart Hybrid Router, Phase 6 Failover, and CDR cost logging."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import ipaddress
import json
from typing import Any
from urllib import error as url_error, parse as url_parse, request as url_request
import uuid

from psycopg import Connection
from psycopg.types.json import Jsonb

from app.config import get_settings
from app.guest_links import complete_guest_link
from app.numbering import is_emergency_number, normalize_number, resolve_caller_cli


def normalize_ip_address(raw: str | None) -> str | None:
    """Normalize an IPv4/IPv6 string (stripping optional :port / [brackets]) or return None."""
    if not raw:
        return None
    val = raw.strip()
    if not val:
        return None
    # Strip trailing ;params if SIP URI host passed
    val = val.split(";", 1)[0].strip()
    if val.startswith("["):
        end_bracket = val.find("]")
        if end_bracket != -1:
            val = val[1:end_bracket]
    elif val.count(":") == 1:
        # IPv4:port
        host_part, port_part = val.rsplit(":", 1)
        if port_part.isdigit():
            val = host_part
    try:
        return str(ipaddress.ip_address(val))
    except ValueError:
        return None


def _resolve_term_ip(conn: Connection, decision: str, owner_type: str, dial_target: str) -> str | None:
    """Resolve the best-known terminating signaling/media IP for CDR audit logging (DEF-18)."""
    settings = get_settings()
    if owner_type == "peered_voip":
        return "172.28.0.70"
    if owner_type == "mock_carrier":
        return "172.28.0.40"
    if owner_type == "real_pstn":
        return normalize_ip_address(settings.real_sip_host)
    if (owner_type == "local" or decision == "ROUTE_GUEST_WEB_IP") and dial_target:
        lookup = dial_target.split("@", 1)[0].replace("sip:", "", 1)
        try:
            from app.ari_continuity import ari_orchestrator

            return ari_orchestrator.get_endpoint_contact_ip(lookup)
        except Exception:
            return None
    return None


def get_pstn_allowlist() -> set[str]:
    settings = get_settings()
    items = set()
    for raw in settings.pstn_allowlist_csv.split(","):
        cleaned = raw.strip()
        if cleaned:
            items.add(normalize_number(cleaned))
    return items


def get_daily_real_pstn_used_seconds(conn: Connection, *, include_reserved: bool = False, default_reserve_sec: int = 180) -> int:
    expr = (
        """
        COALESCE(SUM(
            CASE
                WHEN disposition = 'ROUTED' THEN COALESCE((metadata->>'reserved_seconds')::int, %s)
                ELSE billsec
            END
        ), 0)::int AS used_sec
        """
        if include_reserved
        else "COALESCE(SUM(billsec), 0)::int AS used_sec"
    )
    params: tuple[Any, ...] = (default_reserve_sec,) if include_reserved else ()
    row = conn.execute(
        f"""
        SELECT {expr}
        FROM call_detail_records
        WHERE (
            COALESCE(final_route, route_decision) = 'ROUTE_REAL_PSTN'
            OR (
                COALESCE(final_route, route_decision) = 'ROUTE_FAILOVER_CARRIER'
                AND COALESCE(metadata->>'real_pstn', 'false') = 'true'
            )
        )
          AND started_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
        """,
        params,
    ).fetchone()
    return int(row["used_sec"]) if row else 0


def reap_stale_routed_cdrs(conn: Connection, older_than_minutes: int = 10) -> int:
    """Reconcile orphaned ROUTED CDRs left behind by process restarts to FAILED."""
    rows = conn.execute(
        """
        UPDATE call_detail_records
        SET disposition = 'FAILED',
            ended_at = NOW(),
            metadata = metadata || '{"reaped_stale_routed": true}'::jsonb
        WHERE disposition = 'ROUTED'
          AND started_at < NOW() - make_interval(mins => %s)
        RETURNING id
        """,
        (older_than_minutes,),
    ).fetchall()
    return len(rows)


def _log_blocked_pstn_cdr(
    conn: Connection,
    *,
    call_id: str,
    caller_account: str | None,
    resolved_cli: str,
    target_raw: str,
    normalized: str,
    block_code: str,
    reason: str,
    orig_public_ip: str | None = None,
) -> int:
    row = conn.execute(
        """
        INSERT INTO call_detail_records (
            call_id, caller_account, caller_cli, callee_raw, callee_normalized,
            route_decision, attempted_route, final_route, sip_target,
            cost_per_min_inr, estimated_cost_inr, disposition, ended_at,
            orig_public_ip, metadata
        )
        VALUES (%s, %s, %s, %s, %s, 'ROUTE_BLOCKED_PSTN', 'ROUTE_REAL_PSTN', 'ROUTE_BLOCKED_PSTN', '', 0.0000, 0.0000, 'FAILED', NOW(), %s, %s)
        RETURNING id
        """,
        (
            call_id,
            caller_account,
            resolved_cli,
            target_raw,
            normalized,
            orig_public_ip,
            Jsonb({"owner_type": "real_pstn", "block_code": block_code, "reason": reason}),
        ),
    ).fetchone()
    return int(row["id"])


def _probe_pjsip_reachability(local_user: str) -> dict[str, Any]:
    """Query live ContactStatusChange events first, then Asterisk ARI endpoint state."""
    settings = get_settings()
    try:
        from app.ari_continuity import ari_orchestrator

        observed = ari_orchestrator.is_endpoint_online(local_user)
        if observed is not None:
            return {
                "online": observed,
                "state": "online" if observed else "offline",
                "channel_count": 0,
                "source": "asterisk_ari_contact_events",
            }
    except Exception:
        pass

    if not settings.asterisk_ari_url or not settings.asterisk_ari_user or not settings.asterisk_ari_pass:
        return {"online": None, "state": "unknown", "source": "ari_unconfigured"}

    encoded_user = url_parse.quote(local_user, safe="")
    url = f"{settings.asterisk_ari_url}/ari/endpoints/PJSIP/{encoded_user}"
    creds = base64.b64encode(
        f"{settings.asterisk_ari_user}:{settings.asterisk_ari_pass}".encode("utf-8")
    ).decode("ascii")
    req = url_request.Request(url, headers={"Authorization": f"Basic {creds}"})
    try:
        with url_request.urlopen(req, timeout=0.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        state = str(data.get("state") or "unknown").lower()
        return {
            "online": state == "online",
            "state": state,
            "channel_count": len(data.get("channel_ids") or []),
            "source": "asterisk_ari",
        }
    except (url_error.URLError, url_error.HTTPError, TimeoutError, ValueError, OSError):
        return {"online": None, "state": "unknown", "source": "asterisk_ari_unreachable"}


def resolve_route(
    conn: Connection,
    target_raw: str,
    caller_account: str | None = None,
    override_cli: str | None = None,
    call_id: str | None = None,
    log_cdr: bool = True,
    *,
    asterisk_mode: bool = False,
    orig_ip: str | None = None,
) -> dict[str, Any]:
    """Query Private ENUM first; return primary IP route + optional carrier fallback."""
    settings = get_settings()
    normalized = normalize_number(target_raw)
    effective_call_id = call_id or f"route-{uuid.uuid4().hex[:12]}"
    norm_orig_ip = normalize_ip_address(orig_ip)

    # Gate 9: Mandatory emergency-number intercept (never route 112/911/100/101/102/108 over VoIP)
    if is_emergency_number(target_raw):
        return {
            "call_id": effective_call_id,
            "callee_raw": target_raw,
            "callee_normalized": normalized,
            "route_decision": "ROUTE_EMERGENCY_NATIVE_REQUIRED",
            "owner_type": "emergency",
            "sip_target": "",
            "dial_target": "",
            "resolved_cli": caller_account or "",
            "cost_per_min_inr": 0.0,
            "reason": (
                "Emergency numbers (112/100/101/102/108/911) require a SIM-equipped cellular phone "
                "or native dialer and are not supported over Wi-Fi VoIP."
            ),
            "cdr_id": None,
            "primary_route": None,
            "fallback_route": None,
            "fallback_number": "",
            "fallback_dial_target": "",
            "fallback_sip_target": "",
            "reachability": {"online": False, "state": "emergency_native_required", "source": "dot_112_guard"},
            "ip_online": False,
        }

    # Gate 9: Strict DoT no-CLIR enforcement (forbid anonymous/restricted caller identities)
    try:
        resolved_cli = resolve_caller_cli(conn, caller_account, override_cli)
    except ValueError as exc:
        msg = str(exc)
        clir_res: dict[str, Any] = {
            "call_id": effective_call_id,
            "callee_raw": target_raw,
            "callee_normalized": normalized,
            "route_decision": "ROUTE_CLIR_BLOCKED",
            "block_code": "CLIR_FORBIDDEN",
            "owner_type": "policy",
            "sip_target": "",
            "dial_target": "",
            "resolved_cli": "",
            "cost_per_min_inr": 0.0,
            "reason": msg,
            "cdr_id": None,
            "primary_route": None,
            "fallback_route": None,
            "fallback_number": "",
            "fallback_dial_target": "",
            "fallback_sip_target": "",
            "reachability": {"online": False, "state": "clir_forbidden", "source": "dot_no_clir_guard"},
            "ip_online": False,
        }
        if not asterisk_mode:
            clir_res["_http_error"] = {
                "status_code": 403,
                "detail": {"code": "CLIR_FORBIDDEN", "message": msg},
            }
        return clir_res

    carrier_rate = settings.mock_carrier_rate_per_min_inr.quantize(Decimal("0.0001"))

    # Phase 7: Ephemeral guest_* callers are strictly locked to their creator_account
    # and always billed at ₹0.00/min under ROUTE_GUEST_WEB_IP (zero toll-fraud exposure).
    if caller_account and caller_account.startswith("guest_"):
        guest_row = conn.execute(
            """
            SELECT token, creator_account, caller_cli, guest_sip_user, status, expires_at
            FROM guest_call_links
            WHERE guest_sip_user = %s
              AND status IN ('PENDING', 'ACTIVE')
              AND expires_at > NOW()
            LIMIT 1
            """,
            (caller_account,),
        ).fetchone()
        if guest_row is None or normalized not in (guest_row["creator_account"], normalize_number(guest_row["caller_cli"])):
            return {
                "call_id": effective_call_id,
                "callee_raw": target_raw,
                "callee_normalized": normalized,
                "route_decision": "ROUTE_GUEST_DENIED",
                "owner_type": "guest_web",
                "sip_target": "",
                "dial_target": "",
                "resolved_cli": caller_account,
                "cost_per_min_inr": 0.0,
                "reason": "Guest link is expired or target does not match link creator",
                "cdr_id": None,
                "primary_route": None,
                "fallback_route": None,
                "fallback_number": "",
                "fallback_dial_target": "",
                "fallback_sip_target": "",
                "reachability": {"online": False, "state": "denied", "source": "guest_lock"},
                "ip_online": False,
            }

        creator = guest_row["creator_account"]
        sip_target = f"sip:{creator}@{settings.sip_domain}"
        reachability = _probe_pjsip_reachability(creator)
        norm_term_ip_g = _resolve_term_ip(conn, "ROUTE_GUEST_WEB_IP", "local", creator)
        cdr_id_g: int | None = None
        if log_cdr:
            cdr_g = conn.execute(
                """
                INSERT INTO call_detail_records (
                    call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                    route_decision, attempted_route, final_route, sip_target,
                    cost_per_min_inr, estimated_cost_inr, disposition,
                    orig_public_ip, term_public_ip, metadata
                )
                VALUES (%s, %s, %s, %s, %s, 'ROUTE_GUEST_WEB_IP', 'ROUTE_GUEST_WEB_IP', 'ROUTE_GUEST_WEB_IP', %s, 0.0000, 0.0000, 'ROUTED', %s, %s, %s)
                RETURNING id
                """,
                (
                    effective_call_id,
                    caller_account,
                    f"guest:{guest_row['guest_sip_user']}",
                    target_raw,
                    creator,
                    sip_target,
                    norm_orig_ip,
                    norm_term_ip_g,
                    Jsonb({"owner_type": "guest_web", "guest_token": guest_row["token"], "creator_cli": guest_row["caller_cli"]}),
                ),
            ).fetchone()
            cdr_id_g = int(cdr_g["id"])
            conn.execute(
                "UPDATE guest_call_links SET call_id = %s WHERE token = %s",
                (effective_call_id, guest_row["token"]),
            )
        return {
            "call_id": effective_call_id,
            "callee_raw": target_raw,
            "callee_normalized": creator,
            "route_decision": "ROUTE_GUEST_WEB_IP",
            "owner_type": "guest_web",
            "sip_target": sip_target,
            "dial_target": creator,
            "resolved_cli": guest_row["guest_sip_user"],
            "cost_per_min_inr": 0.0,
            "reason": f"Zero-install guest link calling {creator}",
            "cdr_id": cdr_id_g,
            "primary_route": {
                "route_decision": "ROUTE_GUEST_WEB_IP",
                "owner_type": "guest_web",
                "target": creator,
                "sip_uri": sip_target,
                "cost_per_min_inr": 0.0,
            },
            "fallback_route": None,
            "fallback_number": "",
            "fallback_dial_target": "",
            "fallback_sip_target": "",
            "reachability": reachability,
            "ip_online": bool(reachability["online"]) if reachability["online"] is not None else None,
        }

    # Lookup 1: exact normalized match in Private ENUM / peered IP registry
    enum_row = conn.execute(
        """
        SELECT number_e164, sip_uri, owner_type, priority, description
        FROM private_enum_records
        WHERE number_e164 = %s AND is_reachable = TRUE
        ORDER BY priority ASC, id ASC
        LIMIT 1
        """,
        (normalized,),
    ).fetchone()

    fallback_number = ""
    fallback_dial_target = ""
    fallback_sip_target = ""
    fallback_route: dict[str, Any] | None = None
    has_push_token = False
    push_wake_wait_seconds = 0
    primary_route: dict[str, Any]
    reachability: dict[str, Any]

    if enum_row:
        decision = "ROUTE_FREE_IP"
        sip_target = enum_row["sip_uri"]
        local_user = sip_target.replace("sip:", "", 1).split("@", 1)[0]
        owner_type = enum_row["owner_type"]
        dial_target = local_user if owner_type == "local" else sip_target
        cost_per_min = Decimal("0.0000")
        reason = f"Private ENUM match ({owner_type}: {enum_row['sip_uri']})"

        primary_route = {
            "route_decision": "ROUTE_FREE_IP",
            "owner_type": owner_type,
            "target": dial_target,
            "sip_uri": sip_target,
            "cost_per_min_inr": 0.0,
        }

        if owner_type == "local":
            # Look up subscriber's optional carrier/SIM failover number
            # Companion aliases like 1002-sip map back to subscriber 1002 if exact match missing
            sub_lookup_user = local_user[:-4] if local_user.endswith("-sip") else local_user
            sub_fb = conn.execute(
                """
                SELECT fallback_pstn_number
                FROM subscribers
                WHERE sip_username = %s OR account_code = %s
                LIMIT 1
                """,
                (sub_lookup_user, sub_lookup_user),
            ).fetchone()
            if sub_fb and sub_fb["fallback_pstn_number"]:
                fb_norm = normalize_number(sub_fb["fallback_pstn_number"])
                if settings.trunk_mode == "real_sip":
                    used_sec = get_daily_real_pstn_used_seconds(conn)
                    budget_sec = settings.pstn_daily_budget_minutes * 60
                    if fb_norm in get_pstn_allowlist() and used_sec < budget_sec:
                        real_host = settings.real_sip_host or "real-pstn-trunk"
                        fallback_number = fb_norm
                        fallback_sip_target = f"sip:{fb_norm}@{real_host}"
                        fallback_dial_target = f"PJSIP/{fb_norm}@real-pstn-trunk"
                        fallback_route = {
                            "route_decision": "ROUTE_FAILOVER_CARRIER",
                            "target": fb_norm,
                            "sip_target": fallback_sip_target,
                            "dial_target": fallback_dial_target,
                            "max_call_seconds": settings.pstn_max_call_seconds,
                            "cost_per_min_inr": float(carrier_rate),
                            "real_pstn": True,
                        }
                else:
                    fallback_number = fb_norm
                    fallback_sip_target = f"sip:{fb_norm}@{settings.mock_carrier_trunk}"
                    fallback_dial_target = f"PJSIP/{fb_norm}@{settings.mock_carrier_trunk}"
                    fallback_route = {
                        "route_decision": "ROUTE_FAILOVER_CARRIER",
                        "target": fb_norm,
                        "sip_target": fallback_sip_target,
                        "dial_target": fallback_dial_target,
                        "cost_per_min_inr": float(carrier_rate),
                    }
            reachability = _probe_pjsip_reachability(local_user)
            if settings.push_provider == "fcm":
                tok_row = conn.execute(
                    """
                    SELECT EXISTS(
                        SELECT 1 FROM device_push_tokens
                        WHERE account = %s AND active = TRUE
                    ) AS has_tok
                    """,
                    (sub_lookup_user,),
                ).fetchone()
                if tok_row and tok_row["has_tok"]:
                    has_push_token = True
                    push_wake_wait_seconds = settings.push_wake_wait_seconds
        else:
            reachability = {"online": True, "state": "peered_voip", "source": "private_enum"}
    else:
        # Phase 9: Pluggable real Wi-Fi-to-SIM PSTN trunk with mandatory cost/abuse guardrails
        if settings.trunk_mode == "real_sip":
            allowlist = get_pstn_allowlist()
            if normalized not in allowlist:
                block_msg = f"Destination {normalized} is not in PSTN_ALLOWLIST_CSV"
                cdr_blocked_id = None
                if log_cdr:
                    cdr_blocked_id = _log_blocked_pstn_cdr(
                        conn,
                        call_id=effective_call_id,
                        caller_account=caller_account,
                        resolved_cli=resolved_cli,
                        target_raw=target_raw,
                        normalized=normalized,
                        block_code="PSTN_NUMBER_NOT_ALLOWLISTED",
                        reason=block_msg,
                        orig_public_ip=norm_orig_ip,
                    )
                result_blocked = {
                    "call_id": effective_call_id,
                    "callee_raw": target_raw,
                    "callee_normalized": normalized,
                    "route_decision": "ROUTE_BLOCKED_PSTN",
                    "block_code": "PSTN_NUMBER_NOT_ALLOWLISTED",
                    "owner_type": "real_pstn",
                    "sip_target": "",
                    "dial_target": "",
                    "resolved_cli": resolved_cli,
                    "cost_per_min_inr": 0.0,
                    "max_call_seconds": 0,
                    "reason": block_msg,
                    "cdr_id": cdr_blocked_id,
                }
                if not asterisk_mode:
                    result_blocked["_http_error"] = {
                        "status_code": 403,
                        "detail": {"code": "PSTN_NUMBER_NOT_ALLOWLISTED", "message": block_msg, "cdr_id": cdr_blocked_id},
                    }
                return result_blocked

            # Gate 4 (DEF-03): Serialize real PSTN budget check + reservation using advisory lock
            # and count in-flight ROUTED reservations so concurrent bursts can never overspend.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('callhelper_pstn_daily_budget'))")
            max_call_sec = settings.pstn_max_call_seconds
            used_sec = get_daily_real_pstn_used_seconds(
                conn,
                include_reserved=True,
                default_reserve_sec=max_call_sec,
            )
            budget_sec = settings.pstn_daily_budget_minutes * 60
            if used_sec + max_call_sec > budget_sec:
                block_msg = (
                    f"Daily PSTN budget exceeded ({used_sec}s committed + {max_call_sec}s reserve > {budget_sec}s limit)"
                )
                cdr_blocked_id = None
                if log_cdr:
                    cdr_blocked_id = _log_blocked_pstn_cdr(
                        conn,
                        call_id=effective_call_id,
                        caller_account=caller_account,
                        resolved_cli=resolved_cli,
                        target_raw=target_raw,
                        normalized=normalized,
                        block_code="PSTN_DAILY_BUDGET_EXCEEDED",
                        reason=block_msg,
                        orig_public_ip=norm_orig_ip,
                    )
                result_budget = {
                    "call_id": effective_call_id,
                    "callee_raw": target_raw,
                    "callee_normalized": normalized,
                    "route_decision": "ROUTE_BLOCKED_PSTN",
                    "block_code": "PSTN_DAILY_BUDGET_EXCEEDED",
                    "owner_type": "real_pstn",
                    "sip_target": "",
                    "dial_target": "",
                    "resolved_cli": resolved_cli,
                    "cost_per_min_inr": 0.0,
                    "max_call_seconds": 0,
                    "reason": block_msg,
                    "cdr_id": cdr_blocked_id,
                }
                if not asterisk_mode:
                    result_budget["_http_error"] = {
                        "status_code": 403,
                        "detail": {"code": "PSTN_DAILY_BUDGET_EXCEEDED", "message": block_msg, "cdr_id": cdr_blocked_id},
                    }
                return result_budget

            decision = "ROUTE_REAL_PSTN"
            real_host = settings.real_sip_host or "real-pstn-trunk"
            sip_target = f"sip:{normalized}@{real_host}"
            dial_target = f"PJSIP/{normalized}@real-pstn-trunk"
            resolved_cli = settings.real_sip_caller_id or resolved_cli
            cost_per_min = carrier_rate
            reason = f"Allowlisted real PSTN call (max {settings.pstn_max_call_seconds}s, {max(0, budget_sec - used_sec)}s daily budget left)"
            owner_type = "real_pstn"
            primary_route = {
                "route_decision": "ROUTE_REAL_PSTN",
                "owner_type": owner_type,
                "target": normalized,
                "sip_uri": sip_target,
                "dial_target": dial_target,
                "max_call_seconds": settings.pstn_max_call_seconds,
                "cost_per_min_inr": float(carrier_rate),
            }
            reachability = {"online": True, "state": "real_pstn_allowlisted", "source": "pstn_allowlist"}
        else:
            decision = "ROUTE_MOCK_CARRIER"
            sip_target = f"sip:{normalized}@{settings.mock_carrier_trunk}"
            dial_target = f"PJSIP/{normalized}@{settings.mock_carrier_trunk}"
            cost_per_min = carrier_rate
            reason = "No reachable Private ENUM/IP entry; falling back to simulated carrier trunk"
            owner_type = "mock_carrier"
            primary_route = {
                "route_decision": "ROUTE_MOCK_CARRIER",
                "owner_type": owner_type,
                "target": normalized,
                "sip_uri": sip_target,
                "dial_target": dial_target,
                "cost_per_min_inr": float(carrier_rate),
            }
            reachability = {"online": False, "state": "carrier_only", "source": "private_enum_miss"}

    cdr_id: int | None = None
    if log_cdr:
        conn.execute(
            """
            UPDATE virtual_numbers
            SET last_used_at = NOW()
            WHERE number_e164 = %s AND pool_status = 'active'
            """,
            (resolved_cli,),
        )
        initial_est = cost_per_min if decision == "ROUTE_MOCK_CARRIER" else Decimal("0.0000")
        cdr_meta: dict[str, Any] = {
            "owner_type": owner_type,
            "reason": reason,
            "fallback_number": fallback_number or None,
            "reachability": reachability,
        }
        if decision == "ROUTE_REAL_PSTN":
            cdr_meta["reserved_seconds"] = settings.pstn_max_call_seconds
        norm_term_ip = _resolve_term_ip(conn, decision, owner_type, dial_target)
        cdr = conn.execute(
            """
            INSERT INTO call_detail_records (
                call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                route_decision, attempted_route, final_route, sip_target,
                cost_per_min_inr, estimated_cost_inr, disposition,
                orig_public_ip, term_public_ip, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ROUTED', %s, %s, %s)
            RETURNING id
            """,
            (
                effective_call_id,
                caller_account,
                resolved_cli,
                target_raw,
                normalized,
                decision,
                decision,
                decision,
                sip_target,
                cost_per_min,
                initial_est,
                norm_orig_ip,
                norm_term_ip,
                Jsonb(cdr_meta),
            ),
        ).fetchone()
        cdr_id = int(cdr["id"])

    return {
        "call_id": effective_call_id,
        "callee_raw": target_raw,
        "callee_normalized": normalized,
        "route_decision": decision,
        "owner_type": owner_type,
        "sip_target": sip_target,
        "dial_target": dial_target,
        "resolved_cli": resolved_cli,
        "cost_per_min_inr": float(cost_per_min),
        "reason": reason,
        "cdr_id": cdr_id,
        # Phase 6 structured failover fields (plus flat strings for Asterisk JSON_DECODE)
        "primary_route": primary_route,
        "fallback_route": fallback_route,
        "fallback_number": fallback_number,
        "fallback_dial_target": fallback_dial_target,
        "fallback_sip_target": fallback_sip_target,
        "reachability": reachability,
        "ip_online": bool(reachability["online"]) if reachability["online"] is not None else None,
        "trunk_mode": settings.trunk_mode,
        "has_push_token": has_push_token,
        "push_wake_wait_seconds": push_wake_wait_seconds,
        "continuity_stasis": _is_continuity_stasis_active(decision, owner_type, fallback_number),
        "max_call_seconds": (
            settings.pstn_max_call_seconds
            if (decision == "ROUTE_REAL_PSTN" or (fallback_route and fallback_route.get("real_pstn")))
            else None
        ),
    }


def _is_continuity_stasis_active(decision: str, owner_type: str, fallback_number: str) -> bool:
    settings = get_settings()
    if not (
        settings.ari_continuity_enabled
        and decision == "ROUTE_FREE_IP"
        and owner_type == "local"
        and bool(fallback_number)
    ):
        return False
    try:
        from app.ari_continuity import ari_orchestrator

        return ari_orchestrator.is_connected
    except Exception:
        return False


def record_failover(
    conn: Connection,
    call_id: str,
    reason: str,
    fallback_target: str,
    fallback_sip_target: str | None = None,
    term_public_ip: str | None = None,
) -> dict[str, Any] | None:
    """Record live IP -> Carrier failover on an in-flight call and compute failover_ms."""
    settings = get_settings()
    carrier_rate = settings.mock_carrier_rate_per_min_inr.quantize(Decimal("0.0001"))

    row = conn.execute(
        """
        SELECT id, started_at, attempted_route, metadata
        FROM call_detail_records
        WHERE call_id = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (call_id,),
    ).fetchone()
    if row is None:
        return None

    now = datetime.now(timezone.utc)
    started_at = row["started_at"]
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    failover_ms = max(0, int((now - started_at).total_seconds() * 1000))
    sip_target = fallback_sip_target or f"sip:{fallback_target}@{settings.mock_carrier_trunk}"
    is_real_pstn = (
        settings.trunk_mode == "real_sip"
        and bool(fallback_sip_target)
        and not fallback_sip_target.endswith(f"@{settings.mock_carrier_trunk}")
    )
    meta = dict(row["metadata"] or {})
    meta.update({"failover_reason": reason, "fallback_target": fallback_target, "failover_ms": failover_ms})
    if is_real_pstn:
        meta["real_pstn"] = "true"

    norm_term_ip = normalize_ip_address(term_public_ip) or ("172.28.0.40" if not is_real_pstn else normalize_ip_address(settings.real_sip_host))
    updated = conn.execute(
        """
        UPDATE call_detail_records
        SET route_decision = 'ROUTE_FAILOVER_CARRIER',
            attempted_route = COALESCE(attempted_route, 'ROUTE_FREE_IP'),
            final_route = 'ROUTE_FAILOVER_CARRIER',
            failover_reason = %s,
            failover_ms = %s,
            sip_target = %s,
            cost_per_min_inr = %s,
            estimated_cost_inr = %s,
            term_public_ip = COALESCE(%s, term_public_ip),
            metadata = %s
        WHERE id = %s
        RETURNING id, call_id, caller_account, caller_cli, callee_normalized,
                  route_decision, attempted_route, final_route, failover_reason, failover_ms,
                  sip_target, cost_per_min_inr, estimated_cost_inr, disposition, started_at,
                  orig_public_ip, term_public_ip
        """,
        (reason, failover_ms, sip_target, carrier_rate, carrier_rate, norm_term_ip, Jsonb(meta), row["id"]),
    ).fetchone()
    return updated


def complete_cdr(
    conn: Connection,
    call_id: str,
    disposition: str,
    duration_sec: int,
    billsec: int,
    carrier_billsec_override: int | None = None,
    extra_metadata: dict[str, Any] | None = None,
    orig_public_ip: str | None = None,
    term_public_ip: str | None = None,
) -> dict[str, Any] | None:
    """Finalize CDR on call hangup and calculate pro-rata simulated cost in INR."""
    row = conn.execute(
        """
        SELECT id, caller_account, cost_per_min_inr, route_decision, final_route, metadata
        FROM call_detail_records
        WHERE call_id = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (call_id,),
    ).fetchone()
    if row is None:
        return None

    effective_route = row["final_route"] or row["route_decision"]
    cost_per_min = Decimal(str(row["cost_per_min_inr"]))
    billable_sec = (
        max(0, int(carrier_billsec_override))
        if carrier_billsec_override is not None
        else max(0, int(billsec))
    )
    if disposition == "ANSWERED" and billable_sec > 0 and effective_route in ("ROUTE_MOCK_CARRIER", "ROUTE_FAILOVER_CARRIER", "ROUTE_REAL_PSTN"):
        est_cost = (cost_per_min * Decimal(billable_sec) / Decimal(60)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    else:
        est_cost = Decimal("0.0000")

    merged_meta = dict(row["metadata"] or {})
    if extra_metadata:
        merged_meta.update(extra_metadata)

    norm_orig_ip = normalize_ip_address(orig_public_ip)
    norm_term_ip = normalize_ip_address(term_public_ip)
    updated = conn.execute(
        """
        UPDATE call_detail_records
        SET disposition = %s,
            duration_sec = %s,
            billsec = %s,
            estimated_cost_inr = %s,
            final_route = COALESCE(final_route, route_decision),
            attempted_route = COALESCE(attempted_route, route_decision),
            orig_public_ip = COALESCE(%s, orig_public_ip),
            term_public_ip = COALESCE(%s, term_public_ip),
            metadata = %s,
            ended_at = NOW()
        WHERE id = %s
        RETURNING id, call_id, caller_account, caller_cli, callee_normalized,
                  route_decision, attempted_route, final_route, failover_reason, failover_ms,
                  sip_target, cost_per_min_inr, estimated_cost_inr,
                  disposition, duration_sec, billsec, started_at, ended_at,
                  orig_public_ip, term_public_ip, metadata
        """,
        (disposition, max(duration_sec, 0), max(billsec, 0), est_cost, norm_orig_ip, norm_term_ip, Jsonb(merged_meta), row["id"]),
    ).fetchone()

    # Phase 7 cleanup hook: mark guest link COMPLETED and remove ephemeral PJSIP Realtime rows
    caller_acct = str(row.get("caller_account") or "")
    if effective_route == "ROUTE_GUEST_WEB_IP" or caller_acct.startswith("guest_"):
        complete_guest_link(conn, guest_sip_user=caller_acct, call_id=call_id)

    return updated
