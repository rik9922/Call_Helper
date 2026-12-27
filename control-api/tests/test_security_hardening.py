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


def test_cross_user_cdr_idor_blocked(client: TestClient, internal_headers, invite_code):
    s = uuid.uuid4().hex[:6]
    acct_a = f"sec_a_{s}"
    acct_b = f"sec_b_{s}"
    cid_a = f"pytest-idor-{s}"
    try:
        reg_a = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_a, "display_name": "User A", "password": "strong-password-a", "invite_code": invite_code},
        )
        reg_b = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_b, "display_name": "User B", "password": "strong-password-b", "invite_code": invite_code},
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


def test_enum_list_scoped_to_caller_and_peered_voip(client: TestClient, invite_code):
    s = uuid.uuid4().hex[:6]
    acct_a = f"ena_{s}"
    acct_b = f"enb_{s}"
    try:
        reg_a = client.post("/api/v1/auth/register", json={"account_code": acct_a, "display_name": "Enum A", "password": "strong-password-a", "invite_code": invite_code})
        reg_b = client.post("/api/v1/auth/register", json={"account_code": acct_b, "display_name": "Enum B", "password": "strong-password-b", "invite_code": invite_code})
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


def test_ps_auths_uses_md5_with_zero_plaintext_passwords(client: TestClient, invite_code):
    acct = f"md5_{uuid.uuid4().hex[:6]}"
    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct, "display_name": "MD5 Test", "password": "strong-password-md5", "invite_code": invite_code},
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


def test_h1_xff_spoofing_blocked_without_trusted_proxy_secret(client: TestClient):
    from app.config import get_settings
    from app.main import _client_ip
    from starlette.requests import Request

    # Rotating XFF without valid X-Proxy-Secret must STILL trigger 429 after 5 failures
    for i in range(5):
        r = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
            json={"identifier": "xff_spoof_target", "password": "bad"},
        )
        assert r.status_code == 401
    blocked = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.99"},
        json={"identifier": "xff_spoof_target", "password": "bad"},
    )
    assert blocked.status_code == 429

    # Direct unit test of _client_ip: trusted peer + valid secret honors right-most untrusted hop;
    # trusted peer + wrong secret ignores XFF.
    s = get_settings()
    orig_trusted = set(s.trusted_proxies)
    s.trusted_proxies = {"127.0.0.1"}
    try:
        def make_req(peer: str, headers: list[tuple[bytes, bytes]]) -> Request:
            return Request({
                "type": "http",
                "method": "POST",
                "path": "/api/v1/auth/login",
                "headers": headers,
                "client": (peer, 12345),
            })

        req_ok = make_req("127.0.0.1", [
            (b"x-proxy-secret", s.proxy_shared_secret.encode()),
            (b"x-forwarded-for", b"198.51.100.7, 127.0.0.1"),
        ])
        assert _client_ip(req_ok) == "198.51.100.7"

        req_bad_secret = make_req("127.0.0.1", [
            (b"x-proxy-secret", b"wrong-secret"),
            (b"x-forwarded-for", b"198.51.100.7"),
        ])
        assert _client_ip(req_bad_secret) == "127.0.0.1"

        req_untrusted_peer = make_req("10.0.0.5", [
            (b"x-proxy-secret", s.proxy_shared_secret.encode()),
            (b"x-forwarded-for", b"198.51.100.7"),
        ])
        assert _client_ip(req_untrusted_peer) == "10.0.0.5"
    finally:
        s.trusted_proxies = orig_trusted


def test_m1_sip_key_derivation_isolated_from_jwt_secret():
    from app.config import get_settings
    from app.security import derive_sip_password

    s = get_settings()
    orig_jwt, orig_key, orig_ver = s.jwt_secret, s.sip_derivation_key, s.sip_key_version
    try:
        base = derive_sip_password("1009", "callhelper.local")
        s.jwt_secret = "completely-different-jwt-secret-" + uuid.uuid4().hex
        assert derive_sip_password("1009", "callhelper.local") == base

        s.sip_derivation_key = "rotated-sip-key-" + uuid.uuid4().hex
        assert derive_sip_password("1009", "callhelper.local") != base

        s.sip_derivation_key = orig_key
        s.sip_key_version = orig_ver + 1
        assert derive_sip_password("1009", "callhelper.local") != base
    finally:
        s.jwt_secret, s.sip_derivation_key, s.sip_key_version = orig_jwt, orig_key, orig_ver


def test_m2_invite_only_registration_and_subscriber_cap(client: TestClient, invite_code):
    from app.config import get_settings

    acct = f"inv_{uuid.uuid4().hex[:6]}"
    try:
        missing = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct, "display_name": "No Invite", "password": "strong-password-1"},
        )
        assert missing.status_code == 403

        wrong = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct, "display_name": "Bad Invite", "password": "strong-password-1", "invite_code": "wrong-code"},
        )
        assert wrong.status_code == 403

        s = get_settings()
        orig_cap = s.max_subscribers
        s.max_subscribers = 1  # Already >= 3 seeded accounts
        try:
            capped = client.post(
                "/api/v1/auth/register",
                json={"account_code": acct, "display_name": "Over Cap", "password": "strong-password-1", "invite_code": invite_code},
            )
            assert capped.status_code == 403
        finally:
            s.max_subscribers = orig_cap

        ok = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct, "display_name": "Valid Invite", "password": "strong-password-1", "invite_code": invite_code},
        )
        assert ok.status_code == 201
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))


def test_m3_ed25519_challenge_prevents_username_enumeration(client: TestClient):
    pool = init_pool()
    with pool.connection() as conn:
        before_cnt = conn.execute("SELECT COUNT(*)::int AS c FROM auth_challenges").fetchone()["c"]
    res = client.post("/api/v1/auth/ed25519/challenge", json={"identifier": f"nonexistent_{uuid.uuid4().hex[:8]}"})
    assert res.status_code == 200
    body = res.json()
    assert set(body.keys()) == {"nonce", "expires_at"}
    assert len(body["nonce"]) >= 32
    with pool.connection() as conn:
        after_cnt = conn.execute("SELECT COUNT(*)::int AS c FROM auth_challenges").fetchone()["c"]
    assert after_cnt == before_cnt


def test_c1_override_cli_requires_ownership():
    from app.numbering import resolve_caller_cli

    class _RollbackTest(Exception):
        pass

    pool = init_pool()
    with pool.connection() as conn:
        sub = conn.execute("SELECT id FROM subscribers WHERE account_code = '1001'").fetchone()
        assert sub is not None
        owned_num = f"+918099{uuid.uuid4().int % 1000000:06d}"
        try:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO virtual_numbers (subscriber_id, number_e164, number_type, label, is_default_cli, is_active, pool_status)
                    VALUES (%s, %s, 'virtual_did', 'Temp Owned CLI', FALSE, TRUE, 'active')
                    """,
                    (sub["id"], owned_num),
                )
                # 1001 owns owned_num -> allowed
                assert resolve_caller_cli(conn, "1001", owned_num) == owned_num
                # 1001 does NOT own 1002's +918000001002 or random number -> falls back to 1001's default CLI
                assert resolve_caller_cli(conn, "1001", "+918000001002") == "+918000001001"
                assert resolve_caller_cli(conn, "1001", "+919999888877") == "+918000001001"
                raise _RollbackTest()
        except _RollbackTest:
            pass
