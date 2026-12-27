"""Gate 4 Foundation Tests — DEF-01, DEF-03, DEF-04, DEF-05, DEF-21 & Stale ROUTED Reaper."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import reset_settings
from app.db import init_pool
from app.main import app
from app.rotate_sip_keys import rotate_dynamic_sip_keys
from app.router_logic import reap_stale_routed_cdrs, resolve_route
from app.security import AuthFailureRateLimiter, compute_sip_md5_cred, derive_sip_password, get_redis_client


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _login_user(client: TestClient, account: str) -> dict:
    pw = os.environ[f"SIP_PASS_{account}"]
    res = client.post("/api/v1/auth/login", json={"identifier": account, "password": pw})
    assert res.status_code == 200, res.text
    return res.json()


def test_def01_numbers_pool_scoped_no_cross_account_leak(client: TestClient, internal_headers: dict[str, str]):
    data = _login_user(client, "1002")
    headers = {"Authorization": f"Bearer {data['access_token']}"}
    res = client.get("/api/v1/numbers/pool", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert "summary" in body
    accts = {r["account_code"] for r in body["numbers"] if r["account_code"] is not None}
    assert accts <= {"1002"}, f"Cross-account leak detected: {accts}"
    for r in body["numbers"]:
        assert r["account_code"] in (None, "1002")
        if r["account_code"] is None:
            assert r["last_used_at"] is None

    # Internal token still sees full inventory
    admin_res = client.get("/api/v1/numbers/pool", headers=internal_headers)
    assert admin_res.status_code == 200
    admin_accts = {r["account_code"] for r in admin_res.json()["numbers"] if r["account_code"] is not None}
    assert {"1001", "1002"} <= admin_accts


def test_def03_atomic_pstn_budget_reservation_prevents_overspend():
    pool = init_pool()
    saved = {
        k: os.environ.get(k)
        for k in ("TRUNK_MODE", "PSTN_ALLOWLIST_CSV", "PSTN_DAILY_BUDGET_MINUTES", "PSTN_MAX_CALL_SECONDS", "REAL_SIP_HOST")
    }
    tag = uuid.uuid4().hex[:8]
    cids = [f"g4-race-{tag}-{i}" for i in range(12)]
    barrier = threading.Barrier(len(cids))
    try:
        os.environ["TRUNK_MODE"] = "real_sip"
        os.environ["PSTN_ALLOWLIST_CSV"] = "+919999000001"
        os.environ["PSTN_DAILY_BUDGET_MINUTES"] = "1"
        os.environ["PSTN_MAX_CALL_SECONDS"] = "60"
        os.environ["REAL_SIP_HOST"] = "dryrun.invalid"
        reset_settings()

        def worker(cid: str):
            barrier.wait()
            with pool.connection() as conn:
                with conn.transaction():
                    out = resolve_route(
                        conn,
                        target_raw="+919999000001",
                        caller_account="1001",
                        call_id=cid,
                        log_cdr=True,
                        asterisk_mode=False,
                    )
                    return out.get("route_decision")

        with ThreadPoolExecutor(max_workers=len(cids)) as ex:
            results = list(ex.map(worker, cids))

        allowed = sum(1 for r in results if r == "ROUTE_REAL_PSTN")
        blocked = sum(1 for r in results if r == "ROUTE_BLOCKED_PSTN")
        assert allowed == 1, f"Expected exactly 1 allowed, got {allowed}: {results}"
        assert blocked == len(cids) - 1
    finally:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = ANY(%s)", (cids,))
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        reset_settings()


def test_def04_redis_rate_limiter_shared_across_workers():
    rc = get_redis_client()
    assert rc is not None, "Redis must be reachable in control-api-test"
    ns = f"g4_test_{uuid.uuid4().hex[:6]}"
    w_a = AuthFailureRateLimiter(max_failures=5, window_seconds=60, namespace=ns)
    w_b = AuthFailureRateLimiter(max_failures=5, window_seconds=60, namespace=ns)
    try:
        key = "alice:203.0.113.5"
        allowed = 0
        blocked = 0
        for i in range(8):
            lim = w_a if i % 2 == 0 else w_b
            try:
                lim.check(key)
                lim.record_failure(key)
                allowed += 1
            except HTTPException as exc:
                assert exc.status_code == 429
                blocked += 1
        assert allowed == 5, f"Expected exact global cap 5 across 2 workers, got {allowed}"
        assert blocked == 3
    finally:
        w_a.reset()


def test_def05_sip_key_rotation_cli(client: TestClient, invite_code: str):
    acct = f"rot{uuid.uuid4().hex[:6]}"
    res = client.post(
        "/api/v1/auth/register",
        json={"account_code": acct, "display_name": "Rotate Test", "password": "RotatePassword!1", "invite_code": invite_code},
    )
    assert res.status_code == 201, res.text
    pool = init_pool()
    old_ver = os.environ.get("SIP_KEY_VERSION", "1")
    try:
        with pool.connection() as conn:
            before = conn.execute("SELECT md5_cred, realm FROM ps_auths WHERE id = %s", (acct,)).fetchone()
        assert before is not None
        os.environ["SIP_KEY_VERSION"] = "2"
        reset_settings()
        updated = rotate_dynamic_sip_keys()
        assert updated >= 1
        expected_pw = derive_sip_password(acct, before["realm"])
        expected_ha1 = compute_sip_md5_cred(acct, before["realm"], expected_pw)
        with pool.connection() as conn:
            after = conn.execute("SELECT md5_cred FROM ps_auths WHERE id = %s", (acct,)).fetchone()
        assert after["md5_cred"] == expected_ha1
        assert after["md5_cred"] != before["md5_cred"]
    finally:
        os.environ["SIP_KEY_VERSION"] = old_ver
        reset_settings()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))


def test_def21_refresh_token_rotation_and_device_crud(client: TestClient):
    login_data = _login_user(client, "1001")
    assert "refresh_token" in login_data and len(login_data["refresh_token"]) >= 24
    rt1 = login_data["refresh_token"]

    # Rotate once -> succeeds
    r1 = client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert r1.status_code == 200, r1.text
    rt2 = r1.json()["refresh_token"]
    assert rt2 != rt1

    # Reusing revoked rt1 -> 401
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert reuse.status_code == 401

    # Device CRUD scoped strictly to owner
    hdrs_1001 = {"Authorization": f"Bearer {r1.json()['access_token']}"}
    hdrs_1002 = {"Authorization": f"Bearer {_login_user(client, '1002')['access_token']}"}
    dev_key = f"dev-{uuid.uuid4().hex[:8]}"
    created = client.post(
        "/api/v1/devices",
        headers=hdrs_1001,
        json={"device_key": dev_key, "device_label": "Pixel Lab", "platform": "android"},
    )
    assert created.status_code == 201
    dev_id = created.json()["id"]
    assert client.delete(f"/api/v1/devices/{dev_id}", headers=hdrs_1002).status_code == 404
    assert client.delete(f"/api/v1/devices/{dev_id}", headers=hdrs_1001).status_code == 200
    client.post("/api/v1/auth/logout", json={"refresh_token": rt2})


def test_stale_routed_cdr_reaper():
    pool = init_pool()
    cid = f"g4-stale-{uuid.uuid4().hex[:8]}"
    try:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO call_detail_records (
                        call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                        route_decision, sip_target, disposition, started_at
                    )
                    VALUES (%s, '1001', '+918000001001', '1002', '1002', 'ROUTE_FREE_IP', 'sip:1002@callhelper.local', 'ROUTED', NOW() - INTERVAL '30 minutes')
                    """,
                    (cid,),
                )
                reaped = reap_stale_routed_cdrs(conn, older_than_minutes=10)
                assert reaped >= 1
                row = conn.execute("SELECT disposition, ended_at FROM call_detail_records WHERE call_id = %s", (cid,)).fetchone()
                assert row["disposition"] == "FAILED"
                assert row["ended_at"] is not None
    finally:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))
