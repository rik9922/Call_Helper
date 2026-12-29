"""Internal operational metrics endpoint tests (isolated on callhelper_test)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.main import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def test_metrics_requires_internal_token(client: TestClient, invite_code):
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/api/v1/metrics", params={"format": "prometheus"}).status_code == 401

    acct = f"m9{uuid.uuid4().hex[:6]}"
    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "account_code": acct,
                "display_name": "Metrics User",
                "password": "strong-password-m",
                "invite_code": invite_code,
            },
        )
        assert reg.status_code == 201, reg.text
        auth_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
        # Subscriber JWT must NOT grant access to internal operational metrics.
        assert client.get("/api/v1/metrics", headers=auth_headers).status_code == 401
        assert client.get("/api/v1/metrics", headers=auth_headers, params={"format": "prometheus"}).status_code == 401
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))


def test_metrics_json_shape_and_no_pii(client: TestClient, internal_headers):
    r = client.get("/api/v1/metrics", headers=internal_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    expected_keys = {
        "trunk_mode",
        "cdrs_by_final_route",
        "cdrs_by_disposition",
        "answered_total",
        "answered_ip_free",
        "ip_offload_ratio_pct",
        "orig_ip_last_24h",
        "orig_public_ip_coverage_24h_pct",
        "daily_real_pstn_used_seconds",
        "daily_real_pstn_budget_seconds",
        "subscribers_active",
        "push_tokens_active",
        "dpdp_consented_subscribers",
        "ari",
    }
    assert expected_keys.issubset(body.keys())
    assert body["daily_real_pstn_used_seconds"] >= 0
    assert body["daily_real_pstn_budget_seconds"] >= 0
    assert body["subscribers_active"] >= 0
    assert body["push_tokens_active"] >= 0
    assert body["dpdp_consented_subscribers"] >= 0
    assert 0.0 <= body["ip_offload_ratio_pct"] <= 100.0
    assert 0.0 <= body["orig_public_ip_coverage_24h_pct"] <= 100.0
    assert set(body["ari"].keys()) >= {
        "enabled",
        "connected",
        "active_calls",
        "total_sessions",
        "total_rescues",
        "reachable_contacts_count",
    }

    serialized = r.text.lower()
    for forbidden in ("password_hash", "ed25519_public_key", "fcm_token", "internal_api_token", "jwt_secret"):
        assert forbidden not in serialized


def test_metrics_prometheus_format(client: TestClient, internal_headers):
    r = client.get("/api/v1/metrics", headers=internal_headers, params={"format": "prometheus"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/plain")
    text = r.text
    assert "callhelper_ari_connected " in text
    assert "callhelper_ip_offload_ratio_pct " in text
    assert "callhelper_orig_public_ip_coverage_24h_pct " in text
    assert "callhelper_daily_real_pstn_used_seconds " in text
    assert "callhelper_subscribers_active " in text
    assert "callhelper_dpdp_consented_subscribers " in text


def test_network_summary_jwt_and_row_scoped(client: TestClient, internal_headers, invite_code):
    assert client.get("/api/v1/network/summary").status_code == 401

    suffix = uuid.uuid4().hex[:6]
    acct_a = f"nsa{suffix}"
    acct_b = f"nsb{suffix}"
    cid_a = f"pytest-ns-{suffix}"
    try:
        reg_a = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_a, "display_name": "Net Summary A", "password": "strong-password-a", "invite_code": invite_code},
        )
        reg_b = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_b, "display_name": "Net Summary B", "password": "strong-password-b", "invite_code": invite_code},
        )
        assert reg_a.status_code == 201 and reg_b.status_code == 201
        hdrs_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        hdrs_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

        # Log 1 answered ROUTE_FREE_IP call (60s -> ₹0.35 saved) for User A
        r_res = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "1001", "caller": acct_a, "call_id": cid_a},
        )
        assert r_res.status_code == 200, r_res.text
        r_comp = client.post(
            "/api/v1/cdrs/complete",
            headers=internal_headers,
            json={"call_id": cid_a, "disposition": "ANSWERED", "duration_sec": 62, "billsec": 60},
        )
        assert r_comp.status_code == 200, r_comp.text

        sum_a = client.get("/api/v1/network/summary", headers=hdrs_a)
        assert sum_a.status_code == 200, sum_a.text
        body_a = sum_a.json()
        assert body_a["account_code"] == acct_a
        assert body_a["my_answered_calls"] == 1
        assert body_a["my_ip_free_calls"] == 1
        assert body_a["my_ip_free_seconds"] == 60
        assert body_a["my_carrier_calls"] == 0
        assert body_a["my_ip_offload_ratio_pct"] == 100.0
        assert body_a["my_estimated_savings_inr"] == 0.35
        assert "ari_enabled" in body_a and "ari_connected" in body_a and "trunk_mode" in body_a

        # User B must see strictly zero of User A's calls or savings
        sum_b = client.get("/api/v1/network/summary", headers=hdrs_b)
        assert sum_b.status_code == 200, sum_b.text
        body_b = sum_b.json()
        assert body_b["account_code"] == acct_b
        assert body_b["my_answered_calls"] == 0
        assert body_b["my_ip_free_calls"] == 0
        assert body_b["my_ip_offload_ratio_pct"] == 0.0
        assert body_b["my_estimated_savings_inr"] == 0.0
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
