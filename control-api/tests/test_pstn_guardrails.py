"""Pytest suite for Phase 9 — Pluggable Real PSTN Trunk Cost & Abuse Guardrails."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import get_settings
from app.db import init_pool
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


@pytest.fixture
def real_sip_settings():
    """Temporarily switch in-process Settings to real_sip mode and restore cleanly."""
    s = get_settings()
    orig = (
        s.trunk_mode,
        s.real_sip_host,
        s.real_sip_caller_id,
        s.pstn_allowlist_csv,
        s.pstn_max_call_seconds,
        s.pstn_daily_budget_minutes,
    )
    created_call_ids: list[str] = []
    s.trunk_mode = "real_sip"
    s.real_sip_host = "example-trunk.sip.invalid"
    s.real_sip_caller_id = "+918000001001"
    s.pstn_allowlist_csv = "+919111222333, +919444555666"
    s.pstn_max_call_seconds = 180
    s.pstn_daily_budget_minutes = 15
    try:
        yield s, created_call_ids
    finally:
        (
            s.trunk_mode,
            s.real_sip_host,
            s.real_sip_caller_id,
            s.pstn_allowlist_csv,
            s.pstn_max_call_seconds,
            s.pstn_daily_budget_minutes,
        ) = orig
        if created_call_ids:
            pool = init_pool()
            with pool.connection() as conn:
                with conn.transaction():
                    for cid in created_call_ids:
                        conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))


def test_trunk_status_defaults_to_mock(client: TestClient, internal_headers):
    res = client.get("/api/v1/trunk/status", headers=internal_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["trunk_mode"] == "mock"
    assert body["max_call_seconds"] == 180
    assert body["daily_budget_minutes"] == 15


def test_real_sip_blocks_non_allowlisted_number_with_403(client: TestClient, real_sip_settings, internal_headers):
    _s, cids = real_sip_settings
    cid_api = f"pytest-blk-api-{uuid.uuid4().hex[:6]}"
    cid_ast = f"pytest-blk-ast-{uuid.uuid4().hex[:6]}"
    cids.extend([cid_api, cid_ast])

    res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+919876543210", "caller": "1001", "call_id": cid_api},
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "PSTN_NUMBER_NOT_ALLOWLISTED"

    # Verify blocked attempt was logged in call_detail_records
    pool = init_pool()
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT route_decision, final_route, disposition FROM call_detail_records WHERE call_id = %s",
            (cid_api,),
        ).fetchone()
        assert row is not None
        assert row["route_decision"] == "ROUTE_BLOCKED_PSTN"
        assert row["disposition"] == "FAILED"

    # Asterisk dialplan mode returns 200 JSON with ROUTE_BLOCKED_PSTN for Hangup(21)
    ast_res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+919876543210", "caller": "1001", "call_id": cid_ast, "asterisk": "1"},
    )
    assert ast_res.status_code == 200
    assert ast_res.json()["route_decision"] == "ROUTE_BLOCKED_PSTN"
    assert ast_res.json()["block_code"] == "PSTN_NUMBER_NOT_ALLOWLISTED"


def test_real_sip_allows_allowlisted_number_with_max_call_seconds(client: TestClient, real_sip_settings, internal_headers):
    _s, cids = real_sip_settings
    cid = f"pytest-real-ok-{uuid.uuid4().hex[:6]}"
    cids.append(cid)

    res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "9111222333", "caller": "1001", "call_id": cid},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["route_decision"] == "ROUTE_REAL_PSTN"
    assert body["callee_normalized"] == "+919111222333"
    assert body["dial_target"] == "PJSIP/+919111222333@real-pstn-trunk"
    assert body["resolved_cli"] == "+918000001001"
    assert body["max_call_seconds"] == 180


def test_real_sip_daily_budget_circuit_breaker(client: TestClient, real_sip_settings, internal_headers):
    s, cids = real_sip_settings
    s.pstn_daily_budget_minutes = 2  # 120s limit for test
    cid_seed = f"pytest-budget-seed-{uuid.uuid4().hex[:6]}"
    cid_over = f"pytest-budget-over-{uuid.uuid4().hex[:6]}"
    cids.extend([cid_seed, cid_over])

    # Seed 120 billed seconds of today's ROUTE_REAL_PSTN calls
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO call_detail_records (
                    call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                    route_decision, attempted_route, final_route, sip_target,
                    cost_per_min_inr, estimated_cost_inr, disposition, duration_sec, billsec
                )
                VALUES (%s, '1001', '+918000001001', '+919111222333', '+919111222333',
                        'ROUTE_REAL_PSTN', 'ROUTE_REAL_PSTN', 'ROUTE_REAL_PSTN', 'sip:+919111222333@example',
                        0.3500, 0.7000, 'ANSWERED', 120, 120)
                """,
                (cid_seed,),
            )

    res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+919111222333", "caller": "1001", "call_id": cid_over},
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "PSTN_DAILY_BUDGET_EXCEEDED"


def test_real_sip_failover_skips_non_allowlisted_fallback(client: TestClient, real_sip_settings, internal_headers):
    _s, cids = real_sip_settings
    cid = f"pytest-fb-skip-{uuid.uuid4().hex[:6]}"
    cids.append(cid)

    res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "1002", "caller": "1001", "call_id": cid},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["route_decision"] == "ROUTE_FREE_IP"
    assert body["fallback_number"] == ""
    assert body["fallback_dial_target"] == ""
    assert body["fallback_route"] is None


def test_real_sip_failover_routes_allowlisted_fallback_with_limit(client: TestClient, real_sip_settings, internal_headers):
    _s, cids = real_sip_settings
    cid = f"pytest-fb-allow-{uuid.uuid4().hex[:6]}"
    cids.append(cid)

    pool = init_pool()
    with pool.connection() as conn:
        orig_row = conn.execute(
            "SELECT fallback_pstn_number FROM subscribers WHERE account_code = '1002'"
        ).fetchone()
        orig_fb = orig_row["fallback_pstn_number"] if orig_row else None
        with conn.transaction():
            conn.execute(
                "UPDATE subscribers SET fallback_pstn_number = '+919111222333' WHERE account_code = '1002'"
            )
    try:
        res = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "1002", "caller": "1001", "call_id": cid},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["route_decision"] == "ROUTE_FREE_IP"
        assert body["fallback_dial_target"] == "PJSIP/+919111222333@real-pstn-trunk"
        assert body["max_call_seconds"] == 180
        assert body["fallback_route"]["real_pstn"] is True
    finally:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "UPDATE subscribers SET fallback_pstn_number = %s WHERE account_code = '1002'",
                    (orig_fb,),
                )


def test_real_sip_failover_minutes_count_toward_daily_budget(client: TestClient, real_sip_settings, internal_headers):
    s, cids = real_sip_settings
    s.pstn_daily_budget_minutes = 2  # 120s limit
    cid_seed = f"pytest-fb-bseed-{uuid.uuid4().hex[:6]}"
    cid_over = f"pytest-fb-bover-{uuid.uuid4().hex[:6]}"
    cids.extend([cid_seed, cid_over])

    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO call_detail_records (
                    call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                    route_decision, attempted_route, final_route, sip_target,
                    cost_per_min_inr, estimated_cost_inr, disposition, duration_sec, billsec, metadata
                )
                VALUES (%s, '1001', '+918000001001', '1002', '1002',
                        'ROUTE_FAILOVER_CARRIER', 'ROUTE_FREE_IP', 'ROUTE_FAILOVER_CARRIER',
                        'sip:+919111222333@example-trunk.sip.invalid',
                        0.3500, 0.7000, 'ANSWERED', 120, 120, '{"real_pstn": "true"}'::jsonb)
                """,
                (cid_seed,),
            )

    res = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+919111222333", "caller": "1001", "call_id": cid_over},
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "PSTN_DAILY_BUDGET_EXCEEDED"
