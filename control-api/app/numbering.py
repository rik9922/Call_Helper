"""Number normalization, multi-number assignment, and dynamic pool reclaim helpers."""

from __future__ import annotations

import re
from typing import Any

from psycopg import Connection


def normalize_number(raw: str) -> str:
    """Normalize dialed or claimed numbers while keeping internal SIP aliases intact.

    Examples:
        "+91-8000-0001" -> "+9180000001"
        "91 9999 000001" -> "+919999000001"
        "9999000001" -> "+919999000001"
        "sip:1002@callhelper.local" -> "1002"
        "1002-sip" -> "1002-sip"
    """
    value = raw.strip()
    if value.lower().startswith("sip:"):
        value = value[4:].split("@", 1)[0].split(";", 1)[0]

    # Internal numeric extension or -sip alias (e.g., 1001, 1002-sip, 600)
    if re.fullmatch(r"[A-Za-z0-9_]+-sip", value, flags=re.IGNORECASE):
        return value.lower()
    if re.fullmatch(r"\d{3,6}", value):
        return value

    # Keep alphanumeric aliases untouched (lowercased)
    if re.search(r"[A-Za-z]", value):
        return value.lower()

    compact = re.sub(r"[\s\-().]", "", value)
    if compact.startswith("+"):
        return "+" + re.sub(r"\D", "", compact[1:])
    digits = re.sub(r"\D", "", compact)
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    return digits or value


FORBIDDEN_CLIR_VALUES = frozenset(
    {"anonymous", "restricted", "private", "withheld", "unknown", "unavailable", "blocked"}
)
EMERGENCY_NUMBERS = frozenset({"112", "911", "100", "101", "102", "108", "999"})


def is_emergency_number(raw: str) -> bool:
    """Return True if target matches Indian/international emergency short codes."""
    compact = re.sub(r"[\s\-().]", "", raw.strip())
    if compact.startswith("+91") and len(compact) >= 6:
        compact = compact[3:]
    elif compact.startswith("+"):
        compact = compact[1:]
    return compact in EMERGENCY_NUMBERS


def resolve_caller_cli(conn: Connection, caller_account: str | None, override_cli: str | None = None) -> str:
    """Return the caller's outbound Caller ID from virtual_numbers.

    Enforces DoT no-CLIR policy (Gate 9): anonymous/restricted/withheld caller identities are
    strictly forbidden. A client-supplied override (X-Caller-ID header) is honored ONLY if that
    number is an active virtual number owned by the authenticated caller; otherwise the caller's
    default CLI is used (Phase 17: prevents Caller-ID spoofing).
    """
    if not caller_account or caller_account.strip().lower() in FORBIDDEN_CLIR_VALUES:
        raise ValueError("CLIR_FORBIDDEN: Authenticated subscriber Caller ID is required (DoT no-CLIR policy)")

    # Strip -sip companion suffix when looking up subscriber account_code
    base_account = caller_account[:-4] if caller_account.endswith("-sip") else caller_account
    if override_cli and override_cli.strip().lower() not in FORBIDDEN_CLIR_VALUES:
        wanted = normalize_number(override_cli)
        owned = conn.execute(
            """
            SELECT vn.number_e164
            FROM virtual_numbers vn
            JOIN subscribers s ON s.id = vn.subscriber_id
            WHERE (s.account_code = %s OR s.sip_username = %s)
              AND vn.number_e164 = %s
              AND vn.is_active = TRUE
              AND vn.pool_status = 'active'
            LIMIT 1
            """,
            (base_account, caller_account, wanted),
        ).fetchone()
        if owned:
            return owned["number_e164"]
    row = conn.execute(
        """
        SELECT vn.number_e164
        FROM virtual_numbers vn
        JOIN subscribers s ON s.id = vn.subscriber_id
        WHERE (s.account_code = %s OR s.sip_username = %s)
          AND vn.is_default_cli = TRUE
          AND vn.is_active = TRUE
          AND vn.pool_status = 'active'
        LIMIT 1
        """,
        (base_account, caller_account),
    ).fetchone()
    if row:
        return row["number_e164"]
    return base_account


def sync_enum_for_local_number(conn: Connection, number_e164: str, sip_username: str, sip_domain: str, label: str) -> None:
    """Ensure a local virtual number is resolvable in private_enum_records at ₹0.00/min."""
    sip_uri = f"sip:{sip_username}@{sip_domain}"
    conn.execute(
        """
        INSERT INTO private_enum_records (number_e164, sip_uri, owner_type, priority, is_reachable, description)
        VALUES (%s, %s, 'local', 10, TRUE, %s)
        ON CONFLICT (number_e164) DO UPDATE
            SET sip_uri = EXCLUDED.sip_uri,
                owner_type = 'local',
                is_reachable = TRUE,
                description = EXCLUDED.description,
                updated_at = NOW()
        """,
        (number_e164, sip_uri, f"Virtual number ({label}) -> {sip_username}"),
    )


def reclaim_idle_numbers(conn: Connection, idle_minutes: int) -> list[dict[str, Any]]:
    """Reclaim idle or stale virtual DIDs back to the available pool (atomic)."""
    rows = conn.execute(
        """
        WITH reclaimable AS (
            SELECT id, number_e164, subscriber_id
            FROM virtual_numbers
            WHERE subscriber_id IS NOT NULL
              AND number_type = 'virtual_did'
              AND (
                  pool_status = 'idle'
                  OR (
                      pool_status = 'active'
                      AND is_default_cli = FALSE
                      AND COALESCE(last_used_at, claimed_at, created_at)
                          < NOW() - make_interval(mins => %s)
                  )
              )
        ),
        updated AS (
            UPDATE virtual_numbers vn
            SET subscriber_id = NULL,
                is_default_cli = FALSE,
                pool_status = 'available',
                claimed_at = NULL
            FROM reclaimable r
            WHERE vn.id = r.id
            RETURNING vn.id, vn.number_e164, vn.pool_status, r.subscriber_id AS previous_subscriber_id
        ),
        enum_off AS (
            UPDATE private_enum_records per
            SET is_reachable = FALSE,
                updated_at = NOW()
            FROM updated u
            WHERE per.number_e164 = u.number_e164
              AND per.owner_type = 'local'
        )
        SELECT id, number_e164, pool_status, previous_subscriber_id
        FROM updated
        ORDER BY number_e164
        """,
        (idle_minutes,),
    ).fetchall()
    return list(rows)
