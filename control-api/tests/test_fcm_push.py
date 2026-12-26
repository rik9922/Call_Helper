"""Pytest suite for Phase 15 — Optional Free Firebase Spark FCM Data-Only Push Wake-Up."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import get_settings
from app.db import init_pool
from app.fcm_push import reset_custom_sender, set_custom_sender
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


@pytest.fixture
def fcm_mode():
    s = get_settings()
    orig_provider = s.push_provider
    orig_wait = s.push_wake_wait_seconds
    s.push_provider = "fcm"
    s.push_wake_wait_seconds = 7
    try:
        yield s
    finally:
        s.push_provider = orig_provider
        s.push_wake_wait_seconds = orig_wait
        reset_custom_sender()


def _login_user(client: TestClient, account: str) -> dict[str, str]:
    pw = get_settings().sip_seed_passwords[account]
    res = client.post("/api/v1/auth/login", json={"identifier": account, "password": pw})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _cleanup_device(device_id: str) -> None:
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("DELETE FROM device_push_tokens WHERE device_id = %s", (device_id,))


def test_push_token_endpoints_require_auth(client: TestClient):
    assert client.post(
        "/api/v1/devices/push-token",
        json={"device_id": "dev-unauth", "fcm_token": "tok_" + "a" * 24},
    ).status_code == 401
    assert client.delete("/api/v1/devices/push-token/dev-unauth").status_code == 401


def test_push_token_blocks_cross_account_hijack(client: TestClient):
    headers_1001 = _login_user(client, "1001")
    dev_id = f"dev-hijack-{uuid.uuid4().hex[:6]}"
    res = client.post(
        "/api/v1/devices/push-token",
        headers=headers_1001,
        json={"account": "1002", "device_id": dev_id, "fcm_token": "tok_" + "b" * 24},
    )
    assert res.status_code == 403


def test_push_token_register_rotate_route_flag_and_delete_scope(client: TestClient, fcm_mode, internal_headers):
    headers_1001 = _login_user(client, "1001")
    headers_1002 = _login_user(client, "1002")
    dev_id = f"dev-1002-{uuid.uuid4().hex[:6]}"
    try:
        # Register token for 1002
        r1 = client.post(
            "/api/v1/devices/push-token",
            headers=headers_1002,
            json={
                "device_id": dev_id,
                "fcm_token": "tok_old_" + "x" * 24,
                "app_version": "0.15.0-lab",
            },
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["account"] == "1002"
        assert r1.json()["active"] is True

        # Rotate same device_id
        r2 = client.post(
            "/api/v1/devices/push-token",
            headers=headers_1002,
            json={
                "device_id": dev_id,
                "fcm_token": "tok_new_" + "y" * 24,
                "app_version": "0.15.1-lab",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["id"] == r1.json()["id"]

        # resolve_route reports has_push_token=True when PUSH_PROVIDER=fcm
        route_fcm = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "1002", "caller": "1001", "log_cdr": "false"},
        )
        assert route_fcm.status_code == 200
        assert route_fcm.json()["has_push_token"] is True
        assert route_fcm.json()["push_wake_wait_seconds"] == 7

        # Disabled mode suppresses push wake flag completely
        fcm_mode.push_provider = "disabled"
        route_off = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "1002", "caller": "1001", "log_cdr": "false"},
        )
        assert route_off.status_code == 200
        assert route_off.json()["has_push_token"] is False
        assert route_off.json()["push_wake_wait_seconds"] == 0
        fcm_mode.push_provider = "fcm"

        # 1001 cannot delete 1002's device_id
        del_other = client.delete(f"/api/v1/devices/push-token/{dev_id}", headers=headers_1001)
        assert del_other.status_code == 200
        assert del_other.json()["deleted"] is False

        # 1002 deletes own device_id cleanly
        del_own = client.delete(f"/api/v1/devices/push-token/{dev_id}", headers=headers_1002)
        assert del_own.status_code == 200
        assert del_own.json()["deleted"] is True
    finally:
        _cleanup_device(dev_id)


def test_internal_push_requires_internal_token(client: TestClient):
    payload = {"callee_account": "1002", "call_id": "cid-noauth", "caller_cli": "+918000001001"}
    assert client.post("/api/v1/push/incoming-call", json=payload).status_code in (401, 403)
    assert client.post(
        "/api/v1/push/incoming-call",
        headers={"X-Internal-Token": "wrong-token"},
        json=payload,
    ).status_code in (401, 403)


def test_internal_push_dispatches_data_only_and_deactivates_unregistered(
    client: TestClient, fcm_mode, internal_headers
):
    headers_1002 = _login_user(client, "1002")
    dev_ok = f"dev-ok-{uuid.uuid4().hex[:6]}"
    dev_stale = f"dev-stale-{uuid.uuid4().hex[:6]}"
    tok_ok = "tok_good_" + "1" * 24
    tok_stale = "tok_stale_" + "2" * 24
    captured: list[tuple[str, dict[str, str], int]] = []

    def fake_sender(token: str, data: dict[str, str], ttl: int) -> tuple[str, str]:
        captured.append((token, data, ttl))
        if token == tok_stale:
            return "unregistered", "http_404_unregistered"
        return "sent", "ok"

    set_custom_sender(fake_sender)
    try:
        client.post(
            "/api/v1/devices/push-token",
            headers=headers_1002,
            json={"device_id": dev_ok, "fcm_token": tok_ok},
        )
        client.post(
            "/api/v1/devices/push-token",
            headers=headers_1002,
            json={"device_id": dev_stale, "fcm_token": tok_stale},
        )
        res = client.post(
            "/api/v1/push/incoming-call",
            headers=internal_headers,
            json={"callee_account": "1002", "call_id": "cid-push-1", "caller_cli": "+918000001001"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["dispatched"] is True
        assert body["sent"] == 1
        assert body["deactivated"] == 1
        assert body["failed"] == 0
        assert len(captured) == 2

        for _tok, data, ttl in captured:
            assert data["type"] == "INCOMING_CALL"
            assert data["call_id"] == "cid-push-1"
            assert data["caller_cli"] == "+918000001001"
            assert "expires_at" in data
            assert "notification" not in data
            assert ttl == 25

        # Verify stale token was marked active=FALSE in Postgres
        pool = init_pool()
        with pool.connection() as conn:
            stale_row = conn.execute(
                "SELECT active FROM device_push_tokens WHERE device_id = %s",
                (dev_stale,),
            ).fetchone()
            ok_row = conn.execute(
                "SELECT active FROM device_push_tokens WHERE device_id = %s",
                (dev_ok,),
            ).fetchone()
            assert stale_row["active"] is False
            assert ok_row["active"] is True
    finally:
        _cleanup_device(dev_ok)
        _cleanup_device(dev_stale)


def test_internal_push_timeout_fails_cleanly_for_failover(client: TestClient, fcm_mode, internal_headers):
    headers_1002 = _login_user(client, "1002")
    dev_to = f"dev-to-{uuid.uuid4().hex[:6]}"
    set_custom_sender(lambda _t, _d, _ttl: ("error", "fcm_timeout"))
    try:
        client.post(
            "/api/v1/devices/push-token",
            headers=headers_1002,
            json={"device_id": dev_to, "fcm_token": "tok_timeout_" + "3" * 24},
        )
        res = client.post(
            "/api/v1/push/incoming-call",
            headers=internal_headers,
            json={"callee_account": "1002", "call_id": "cid-timeout-1", "caller_cli": "+918000001001"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["dispatched"] is False
        assert body["sent"] == 0
        assert body["failed"] == 1
    finally:
        _cleanup_device(dev_to)
