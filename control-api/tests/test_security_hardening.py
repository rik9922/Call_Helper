"""Phase 12 security test suite: route deduplication, trust tiers, IDOR, rate limiting, and docs disabled."""

from __future__ import annotations

import uuid

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


def test_zero_duplicate_routes():
    seen: set[tuple[str, str]] = set()
    duplicates: list[tuple[str, str]] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods or ():
            if method in ("HEAD", "OPTIONS"):
                continue
            key = (method, route.path)
            if key in seen:
                duplicates.append(key)
            seen.add(key)
    assert duplicates == [], f"Duplicate routes detected: {duplicates}"


def test_unauthenticated_and_bad_internal_token_rejected(client: TestClient):
    user_jwt_endpoints = [
        ("GET", "/api/v1/cdrs"),
        ("GET", "/api/v1/cdrs/by-call-id/nonexistent-call"),
        ("GET", "/api/v1/enum"),
        ("GET", "/api/v1/numbers"),
        ("GET", "/api/v1/numbers/pool"),
        ("GET", "/api/v1/trunk/status"),
        ("GET", "/api/v1/route/preview?target=1002"),
    ]
    for method, path in user_jwt_endpoints:
        res = client.request(method, path)
        assert res.status_code == 401, f"Expected 401 for unauth {method} {path}, got {res.status_code}"

    internal_endpoints = [
        ("GET", "/api/v1/route/resolve?target=1002", None),
        ("POST", "/api/v1/route/resolve", {"target": "1002"}),
        ("POST", "/api/v1/enum", {"number": "+919800009999", "sip_uri": "sip:x@y.local"}),
        ("POST", "/api/v1/cdrs/complete", {"call_id": "x", "disposition": "FAILED", "duration_sec": 0, "billsec": 0}),
        ("POST", "/api/v1/cdrs/failover", {"call_id": "x", "reason": "TEST", "fallback_target": "+919999000001"}),
        ("POST", "/api/v1/numbers/pool/reclaim", {"idle_minutes": 60}),
        ("POST", "/api/v1/guest-links/cleanup", None),
        ("POST", "/api/v1/guest-links/fake-token/complete", None),
    ]
    for method, path, body in internal_endpoints:
        res = client.request(method, path, json=body)
        assert res.status_code == 401, f"Expected 401 for unauth {method} {path}, got {res.status_code}"

        bad = client.request(method, path, headers={"X-Internal-Token": "wrong-token"}, json=body)
        assert bad.status_code == 401, f"Expected 401 for bad internal token {method} {path}, got {bad.status_code}"


def test_cross_user_cdr_idor_blocked(client: TestClient, internal_headers):
    s = uuid.uuid4().hex[:6]
    acct_a = f"sec_a_{s}"
    acct_b = f"sec_b_{s}"
    cid_a = f"pytest-idor-{s}"
    try:
        reg_a = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_a, "display_name": "User A", "password": "strong-password-a"},
        )
        reg_b = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_b, "display_name": "User B", "password": "strong-password-b"},
        )
        assert reg_a.status_code == 201 and reg_b.status_code == 201
        hdrs_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        hdrs_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

        # Create CDR owned by User A calling mock carrier
        rt = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "+919999000001", "caller": acct_a, "call_id": cid_a},
        )
        assert rt.status_code == 200

        # User A CAN read own CDR
        assert client.get(f"/api/v1/cdrs/by-call-id/{cid_a}", headers=hdrs_a).status_code == 200
        a_list = client.get("/api/v1/cdrs", headers=hdrs_a).json()
        assert any(r["call_id"] == cid_a for r in a_list)

        # User B CANNOT read User A's CDR (empty list + 403 by call_id)
        b_list = client.get("/api/v1/cdrs", headers=hdrs_b).json()
        assert not any(r["call_id"] == cid_a for r in b_list)
        b_by_id = client.get(f"/api/v1/cdrs/by-call-id/{cid_a}", headers=hdrs_b)
        assert b_by_id.status_code == 403
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid_a,))
                for acc in (acct_a, acct_b):
                    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_auths WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_aors WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acc,))
                    conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acc,))


def test_login_rate_limiter_returns_429_after_five_failures(client: TestClient):
    import os
    for i in range(5):
        res = client.post("/api/v1/auth/login", json={"identifier": "rl_probe_user", "password": f"bad-{i}"})
        assert res.status_code == 401, f"Attempt {i + 1}: expected 401, got {res.status_code}"
    sixth = client.post("/api/v1/auth/login", json={"identifier": "rl_probe_user", "password": "bad-final"})
    assert sixth.status_code == 429

    # Different valid account from the exact same client IP (e.g. behind Next.js proxy) must NOT be locked out
    other = client.post("/api/v1/auth/login", json={"identifier": "1001", "password": os.environ["SIP_PASS_1001"]})
    assert other.status_code == 200, f"Expected 200 for unrelated user from same IP, got {other.status_code}"


def test_enum_list_scoped_to_caller_and_peered_voip(client: TestClient):
    s = uuid.uuid4().hex[:6]
    acct_a = f"ena_{s}"
    acct_b = f"enb_{s}"
    try:
        reg_a = client.post("/api/v1/auth/register", json={"account_code": acct_a, "display_name": "Enum A", "password": "strong-password-a"})
        reg_b = client.post("/api/v1/auth/register", json={"account_code": acct_b, "display_name": "Enum B", "password": "strong-password-b"})
        assert reg_a.status_code == 201 and reg_b.status_code == 201
        hdrs_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

        rows_b = client.get("/api/v1/enum", headers=hdrs_b)
        assert rows_b.status_code == 200
        entries = rows_b.json()
        nums_b = {r["number_e164"] for r in entries}
        assert acct_b in nums_b
        assert acct_a not in nums_b
        assert any(r["owner_type"] == "peered_voip" for r in entries)
        # Ensure unrelated local subscriber 1001 is not leaked to User B
        assert "1001" not in nums_b
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                for acc in (acct_a, acct_b):
                    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_auths WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_aors WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acc,))
                    conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acc,))


def test_docs_disabled_when_flag_false(client: TestClient):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_pure_ip_burst_limiter_blocks_credential_spraying(client: TestClient):
    for i in range(30):
        res = client.post(
            "/api/v1/auth/login",
            json={"identifier": f"spray_{i}", "password": "wrong-password"},
        )
        assert res.status_code == 401, f"Spray attempt {i + 1}: expected 401, got {res.status_code}"
    thirty_first = client.post(
        "/api/v1/auth/login",
        json={"identifier": "spray_30", "password": "wrong-password"},
    )
    assert thirty_first.status_code == 429


def test_ps_auths_uses_md5_with_zero_plaintext_passwords(client: TestClient):
    acct = f"md5_{uuid.uuid4().hex[:6]}"
    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct, "display_name": "MD5 Test", "password": "strong-password-md5"},
        )
        assert reg.status_code == 201, reg.text
        pool = init_pool()
        with pool.connection() as conn:
            rows = conn.execute("SELECT id, auth_type, password, md5_cred FROM ps_auths").fetchall()
            assert rows, "Expected ps_auths rows"
            for row in rows:
                assert row["auth_type"] == "md5", f"Expected md5 for {row['id']}, got {row['auth_type']}"
                assert row["password"] is None, f"Plaintext password remained for {row['id']}"
                assert row["md5_cred"] and len(row["md5_cred"]) == 32, f"Invalid md5_cred for {row['id']}"
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))
