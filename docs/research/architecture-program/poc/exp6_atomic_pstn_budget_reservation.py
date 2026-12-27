#!/usr/bin/env python3
"""
Gate 2 EXP-6 — Atomic PostgreSQL PSTN Budget Reservation PoC (Isolated `callhelper_test` DB).

Compares against DEF-03 (5/5 concurrent calls bypassed a 60s budget = 300s exposure):
Uses pg_advisory_xact_lock + counts both completed billsec AND in-flight ROUTED reservations
inside one transaction so 20 concurrent threads against a 60s budget allow EXACTLY 1 call (0s overspend).
"""
from __future__ import annotations

import datetime
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.config import reset_settings
from app.db import close_pool, init_pool


def atomic_reserve_pstn(conn, call_id: str, daily_budget_sec: int, max_call_sec: int) -> tuple[bool, int, int]:
    """Atomically reserve `max_call_sec` against today's real PSTN budget inside caller's tx."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('callhelper_pstn_daily_budget'))")
    row = conn.execute(
        """
        SELECT COALESCE(SUM(
            CASE
                WHEN disposition = 'ROUTED' THEN COALESCE((metadata->>'reserved_seconds')::int, %s)
                ELSE billsec
            END
        ), 0)::int AS committed_sec
        FROM call_detail_records
        WHERE COALESCE(final_route, route_decision) = 'ROUTE_REAL_PSTN'
          AND started_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
        """,
        (max_call_sec,),
    ).fetchone()
    committed = int(row["committed_sec"])
    if committed + max_call_sec > daily_budget_sec:
        return False, committed, committed
    conn.execute(
        """
        INSERT INTO call_detail_records (
            call_id, caller_account, caller_cli, callee_raw, callee_normalized,
            route_decision, attempted_route, final_route, sip_target,
            cost_per_min_inr, estimated_cost_inr, disposition, metadata
        )
        VALUES (%s, '1001', '+918000001001', '+919999000001', '+919999000001',
                'ROUTE_REAL_PSTN', 'ROUTE_REAL_PSTN', 'ROUTE_REAL_PSTN', 'sip:+919999000001@dryrun.invalid',
                0.3500, 0.3500, 'ROUTED', jsonb_build_object('reserved_seconds', %s))
        """,
        (call_id, max_call_sec),
    )
    return True, committed, committed + max_call_sec


def main() -> int:
    print("=== EXP-6: Atomic PostgreSQL PSTN Budget Reservation PoC ===")
    print("Timestamp UTC:", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    user = os.environ.get("POSTGRES_USER", "callhelper")
    pw = os.environ.get("POSTGRES_PASSWORD", "")
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    os.environ["DATABASE_URL"] = f"postgresql://{user}:{pw}@{host}:{port}/callhelper_test"

    close_pool()
    reset_settings()
    pool = init_pool()

    with pool.connection() as conn:
        db = conn.execute("SELECT current_database() AS db").fetchone()["db"]
        assert db == "callhelper_test", f"ABORT: refusing non-test DB {db}"
        print(f"Verified isolated DB: {db}")

    budget_sec = 60
    max_call_sec = 60
    n = 20
    tag = uuid.uuid4().hex[:8]
    cids = [f"exp6-atomic-{tag}-{i}" for i in range(n)]
    barrier = threading.Barrier(n)

    def worker(cid: str):
        barrier.wait()
        with pool.connection() as conn:
            with conn.transaction():
                ok, before, after = atomic_reserve_pstn(conn, cid, budget_sec, max_call_sec)
                return cid, ok, before, after

    try:
        with ThreadPoolExecutor(max_workers=n) as ex:
            results = list(ex.map(worker, cids))
        allowed = [r for r in results if r[1]]
        blocked = [r for r in results if not r[1]]
        print(f"CONCURRENT_THREADS={n} | ALLOWED={len(allowed)} | BLOCKED={len(blocked)}")
        print(f"MAX_EXPOSURE={len(allowed) * max_call_sec}s vs DAILY_BUDGET={budget_sec}s (OVERSPEND={max(0, len(allowed)*max_call_sec - budget_sec)}s)")
        print("Sample allowed:", allowed[:2])
        print("Sample blocked:", blocked[:2])
        ok = len(allowed) == 1 and len(blocked) == n - 1
        print(f"EXP6_OVERALL={'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = ANY(%s)", (cids,))
        print("Cleanup: deleted temporary exp6-atomic-* rows from callhelper_test.")


if __name__ == "__main__":
    raise SystemExit(main())
