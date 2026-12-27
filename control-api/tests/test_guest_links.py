"""Pytest suite for Phase 7 — Ephemeral 1-Tap Guest Call Links & Realtime cleanup."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.guest_links import guest_rate_limiter
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


@pytest.fixture(autouse=True)
def reset_limiter():
    guest_rate_limiter.reset()
    yield
    guest_rate_limiter.reset()


def _create_temp_creator(client: TestClient, invite_code: str):
    suffix = uuid.uuid4().hex[:6]
    acct = f"gl_{suffix}"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "account_code": acct,
            "display_name": "Guest Link Creator",
            "password": "strong-test-password",
            "invite_code": invite_code,
        },
    )
    assert reg.status_code == 201, reg.text
    return acct, reg.json()["access_token"]


def _cleanup_creator_and_links(acct: str):
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            rows = conn.execute(
                "SELECT guest_sip_user FROM guest_call_links WHERE creator_account = %s",
                (acct,),
            ).fetchall()
            for r in rows:
                gu = r["guest_sip_user"]
                conn.execute("DELETE FROM call_detail_records WHERE caller_account = %s", (gu,))
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (gu,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (gu,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (gu,))
            conn.execute("DELETE FROM guest_call_links WHERE creator_account = %s", (acct,))
            conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
            conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
            conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
            conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
            conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))


def test_guest_link_create_accept_single_use_and_hangup_cleanup(client: TestClient, internal_headers, invite_code):
    acct, jwt_token = _create_temp_creator(client, invite_code)
    try:
        headers = {"Authorization": f"Bearer {jwt_token}"}

        # 1. Create ephemeral link
        created = client.post("/api/v1/guest-links", headers=headers, json={"host": "192.168.1.38", "ttl_seconds": 600})
        assert created.status_code == 201, created.text
        data = created.json()
        token = data["token"]
        guest_user = data["guest_sip_user"]
        assert guest_user.startswith("guest_")
        assert data["url"] == f"https://192.168.1.38:3000/c/{token}"
        assert data["status"] == "PENDING"

        # Verify PJSIP Realtime rows exist with context='from-guest'
        pool = init_pool()
        with pool.connection() as conn:
            ep = conn.execute("SELECT id, context FROM ps_endpoints WHERE id = %s", (guest_user,)).fetchone()
            assert ep is not None and ep["context"] == "from-guest"

        # 2. Unauthenticated GET returns caller info
        pub = client.get(f"/api/v1/guest-links/{token}")
        assert pub.status_code == 200
        assert pub.json()["creator_account"] == acct
        assert pub.json()["status"] == "PENDING"

        # 3. First accept issues ephemeral SIP creds & marks ACTIVE
        acc = client.post(f"/api/v1/guest-links/{token}/accept", json={"host": "192.168.1.38"})
        assert acc.status_code == 200, acc.text
        acc_body = acc.json()
        assert acc_body["status"] == "ACTIVE"
        assert acc_body["sip_username"] == guest_user
        assert acc_body["target_account"] == acct
        assert acc_body["wss_url"] == "wss://192.168.1.38:8443/ws"
        assert any(s["urls"].startswith("turns:") for s in acc_body["ice_servers"])

        # 4. Second accept on same single-use token is rejected (410 Gone)
        acc2 = client.post(f"/api/v1/guest-links/{token}/accept", json={"host": "192.168.1.38"})
        assert acc2.status_code == 410

        # 5. Guest destination lock: allowed for creator_account, blocked for carrier numbers
        cid = f"pytest-guest-{uuid.uuid4().hex[:8]}"
        rt_ok = client.get("/api/v1/route/resolve", headers=internal_headers, params={"target": acct, "caller": guest_user, "call_id": cid})
        assert rt_ok.status_code == 200
        assert rt_ok.json()["route_decision"] == "ROUTE_GUEST_WEB_IP"
        assert rt_ok.json()["cost_per_min_inr"] == 0.0

        rt_blocked = client.get("/api/v1/route/resolve", headers=internal_headers, params={"target": "+919999000001", "caller": guest_user})
        assert rt_blocked.status_code == 200
        assert rt_blocked.json()["route_decision"] == "ROUTE_GUEST_DENIED"

        # 6. Call hangup via /api/v1/cdrs/complete marks link COMPLETED & purges Realtime rows
        fin = client.post(
            "/api/v1/cdrs/complete",
            headers=internal_headers,
            json={"call_id": cid, "disposition": "ANSWERED", "duration_sec": 6, "billsec": 5},
        )
        assert fin.status_code == 200
        assert fin.json()["route_decision"] == "ROUTE_GUEST_WEB_IP"
        assert fin.json()["estimated_cost_inr"] == 0.0

        # Re-opening GET returns 410 Gone and ps_endpoints/ps_auths/ps_aors rows are gone
        pub_after = client.get(f"/api/v1/guest-links/{token}")
        assert pub_after.status_code == 410
        with pool.connection() as conn:
            assert conn.execute("SELECT COUNT(*) AS c FROM ps_endpoints WHERE id = %s", (guest_user,)).fetchone()["c"] == 0
            assert conn.execute("SELECT COUNT(*) AS c FROM ps_auths WHERE id = %s", (guest_user,)).fetchone()["c"] == 0
            assert conn.execute("SELECT COUNT(*) AS c FROM ps_aors WHERE id = %s", (guest_user,)).fetchone()["c"] == 0
    finally:
        _cleanup_creator_and_links(acct)


def test_guest_link_ttl_expiry_cleanup(client: TestClient, internal_headers, invite_code):
    acct, jwt_token = _create_temp_creator(client, invite_code)
    try:
        created = client.post("/api/v1/guest-links", headers={"Authorization": f"Bearer {jwt_token}"}, json={"host": "localhost"})
        assert created.status_code == 201
        token = created.json()["token"]
        guest_user = created.json()["guest_sip_user"]

        # Force expires_at into the past and trigger cleanup
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("UPDATE guest_call_links SET expires_at = NOW() - INTERVAL '1 minute' WHERE token = %s", (token,))

        cl = client.post("/api/v1/guest-links/cleanup", headers=internal_headers)
        assert cl.status_code == 200
        assert guest_user in cl.json()["cleaned_users"]

        pub = client.get(f"/api/v1/guest-links/{token}")
        assert pub.status_code == 410
        with pool.connection() as conn:
            assert conn.execute("SELECT status FROM guest_call_links WHERE token = %s", (token,)).fetchone()["status"] == "EXPIRED"
            assert conn.execute("SELECT COUNT(*) AS c FROM ps_endpoints WHERE id = %s", (guest_user,)).fetchone()["c"] == 0
    finally:
        _cleanup_creator_and_links(acct)


def test_guest_link_public_endpoint_rate_limited(client: TestClient):
    orig_max = guest_rate_limiter.max_requests
    guest_rate_limiter.max_requests = 3
    try:
        for _ in range(3):
            res = client.get("/api/v1/guest-links/nonexistent-rate-test")
            assert res.status_code == 404
        blocked = client.get("/api/v1/guest-links/nonexistent-rate-test")
        assert blocked.status_code == 429
    finally:
        guest_rate_limiter.max_requests = orig_max
