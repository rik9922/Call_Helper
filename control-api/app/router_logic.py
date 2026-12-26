"""Private ENUM lookup, Smart Hybrid Router, and CDR cost logging."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import uuid

from psycopg import Connection
from psycopg.types.json import Jsonb

from app.config import get_settings
from app.numbering import normalize_number, resolve_caller_cli


def resolve_route(
    conn: Connection,
    target_raw: str,
    caller_account: str | None = None,
    override_cli: str | None = None,
    call_id: str | None = None,
    log_cdr: bool = True,
) -> dict[str, Any]:
    """Query Private ENUM first; return ROUTE_FREE_IP (₹0.00/min) or fallback ROUTE_MOCK_CARRIER."""
    settings = get_settings()
    normalized = normalize_number(target_raw)
    resolved_cli = resolve_caller_cli(conn, caller_account, override_cli)
    effective_call_id = call_id or f"route-{uuid.uuid4().hex[:12]}"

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

    if enum_row:
        decision = "ROUTE_FREE_IP"
        sip_target = enum_row["sip_uri"]
        # Extract clean Asterisk dial target for local endpoints
        local_user = sip_target.replace("sip:", "", 1).split("@", 1)[0]
        dial_target = local_user if enum_row["owner_type"] == "local" else sip_target
        cost_per_min = Decimal("0.0000")
        reason = f"Private ENUM match ({enum_row['owner_type']}: {enum_row['sip_uri']})"
        owner_type = enum_row["owner_type"]
    else:
        decision = "ROUTE_MOCK_CARRIER"
        sip_target = f"sip:{normalized}@{settings.mock_carrier_trunk}"
        dial_target = f"PJSIP/{normalized}@{settings.mock_carrier_trunk}"
        cost_per_min = settings.mock_carrier_rate_per_min_inr.quantize(Decimal("0.0001"))
        reason = "No reachable Private ENUM/IP entry; falling back to simulated carrier trunk"
        owner_type = "mock_carrier"

    cdr_id: int | None = None
    if log_cdr:
        # Update caller's active CLI last_used_at if known
        conn.execute(
            """
            UPDATE virtual_numbers
            SET last_used_at = NOW()
            WHERE number_e164 = %s AND pool_status = 'active'
            """,
            (resolved_cli,),
        )
        # Simulated 1-minute reservation cost logged up front on carrier fallback; finalized on hangup.
        initial_est = cost_per_min if decision == "ROUTE_MOCK_CARRIER" else Decimal("0.0000")
        cdr = conn.execute(
            """
            INSERT INTO call_detail_records (
                call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                route_decision, sip_target, cost_per_min_inr, estimated_cost_inr,
                disposition, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ROUTED', %s)
            RETURNING id
            """,
            (
                effective_call_id,
                caller_account,
                resolved_cli,
                target_raw,
                normalized,
                decision,
                sip_target,
                cost_per_min,
                initial_est,
                Jsonb({"owner_type": owner_type, "reason": reason}),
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
    }


def complete_cdr(
    conn: Connection,
    call_id: str,
    disposition: str,
    duration_sec: int,
    billsec: int,
) -> dict[str, Any] | None:
    """Finalize CDR on call hangup and calculate pro-rata simulated cost in INR."""
    row = conn.execute(
        """
        SELECT id, cost_per_min_inr, route_decision
        FROM call_detail_records
        WHERE call_id = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (call_id,),
    ).fetchone()
    if row is None:
        return None

    cost_per_min = Decimal(str(row["cost_per_min_inr"]))
    if disposition == "ANSWERED" and billsec > 0 and row["route_decision"] == "ROUTE_MOCK_CARRIER":
        est_cost = (cost_per_min * Decimal(billsec) / Decimal(60)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    else:
        est_cost = Decimal("0.0000")

    updated = conn.execute(
        """
        UPDATE call_detail_records
        SET disposition = %s,
            duration_sec = %s,
            billsec = %s,
            estimated_cost_inr = %s,
            ended_at = NOW()
        WHERE id = %s
        RETURNING id, call_id, caller_account, caller_cli, callee_normalized,
                  route_decision, sip_target, cost_per_min_inr, estimated_cost_inr,
                  disposition, duration_sec, billsec, started_at, ended_at
        """,
        (disposition, max(duration_sec, 0), max(billsec, 0), est_cost, row["id"]),
    ).fetchone()
    return updated
