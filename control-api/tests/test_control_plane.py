"""Pytest suite verifying Phase 2 SIM-less Control Plane & Private ENUM Smart Router.

Runs against the real PostgreSQL database via FastAPI TestClient and cleans up
test-created rows cleanly.
"""

from __future__ import annotations

import base64
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


@pytest.fixture
def cleanup_registry():
    """Track created test accounts/numbers/ENUM/CDRs and delete after each test."""
    data = {"accounts": [], "numbers": [], "enum_numbers": [], "call_ids": []}
    yield data
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            for cid in data["call_ids"]:
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))
            for num in data["enum_numbers"]:
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (num,))
            for num in data["numbers"]:
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (num,))
                conn.execute("DELETE FROM virtual_numbers WHERE number_e164 = %s", (num,))
            for acc in data["accounts"]:
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acc,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acc,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acc,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acc,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acc,))


def test_health(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "service": "control-api"}


def test_simless_password_signup_and_login(client: TestClient, cleanup_registry, invite_code):
    suffix = uuid.uuid4().hex[:6]
    acct = f"pw_{suffix}"
    email = f"{acct}@simless.local"
    cleanup_registry["accounts"].append(acct)

    # Zero SMS OTP signup via email + password
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "account_code": acct,
            "display_name": "SIM-less Password User",
            "email": email,
            "password": "correct-horse-battery-staple",
            "invite_code": invite_code,
        },
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    assert reg.json()["subscriber"]["auth_method"] == "password"

    # Bad password rejected
    bad = client.post("/api/v1/auth/login", json={"identifier": email, "password": "wrong-password"})
    assert bad.status_code == 401

    # Valid login returns JWT
    good = client.post("/api/v1/auth/login", json={"identifier": email, "password": "correct-horse-battery-staple"})
    assert good.status_code == 200
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {good.json()['access_token']}"})
    assert me.status_code == 200
    assert me.json()["account_code"] == acct

    # Verify initial registration JWT also works and dynamic PJSIP Realtime creds exist
    me2 = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me2.status_code == 200
    sip_creds = client.get("/api/v1/auth/sip-credentials?host=localhost", headers={"Authorization": f"Bearer {token}"})
    assert sip_creds.status_code == 200, sip_creds.text
    assert sip_creds.json()["sip_username"] == acct


def test_simless_ed25519_keypair_signup_and_challenge_login(client: TestClient, cleanup_registry, invite_code):
    suffix = uuid.uuid4().hex[:6]
    acct = f"ed_{suffix}"
    cleanup_registry["accounts"].append(acct)

    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")

    reg = client.post(
        "/api/v1/auth/register",
        json={
            "account_code": acct,
            "display_name": "SIM-less Ed25519 User",
            "ed25519_public_key": pub_b64,
            "invite_code": invite_code,
        },
    )
    assert reg.status_code == 201, reg.text
    assert reg.json()["subscriber"]["auth_method"] == "ed25519"

    # Request challenge nonce
    ch = client.post("/api/v1/auth/ed25519/challenge", json={"identifier": acct})
    assert ch.status_code == 200
    nonce = ch.json()["nonce"]

    # Wrong signature rejected
    wrong_sig = base64.b64encode(b"\x00" * 64).decode("ascii")
    bad_v = client.post("/api/v1/auth/ed25519/verify", json={"identifier": acct, "nonce": nonce, "signature": wrong_sig})
    assert bad_v.status_code == 401

    # Valid Ed25519 signature accepted
    sig = base64.b64encode(priv.sign(nonce.encode("utf-8"))).decode("ascii")
    ok_v = client.post("/api/v1/auth/ed25519/verify", json={"identifier": acct, "nonce": nonce, "signature": sig})
    assert ok_v.status_code == 200, ok_v.text
    assert ok_v.json()["access_token"]

    # Replay of same nonce rejected
    replay = client.post("/api/v1/auth/ed25519/verify", json={"identifier": acct, "nonce": nonce, "signature": sig})
    assert replay.status_code == 401


def test_multi_number_assignment_caller_id_switch_and_pool_reclaim(client: TestClient, cleanup_registry, internal_headers, invite_code):
    suffix = uuid.uuid4().hex[:6]
    acct = f"mn_{suffix}"
    cleanup_registry["accounts"].append(acct)

    # Generate unique virtual numbers to avoid colliding with pre-seeded numbers
    num_a = f"+918100{int(suffix, 16) % 900000 + 100000}"
    num_b = f"+918200{int(suffix, 16) % 900000 + 100000}"
    cleanup_registry["numbers"].extend([num_a, num_b])

    reg = client.post(
        "/api/v1/auth/register",
        json={"account_code": acct, "display_name": "Multi Number User", "password": "strong-test-password", "invite_code": invite_code},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # Claim two virtual numbers
    c1 = client.post("/api/v1/numbers/claim", headers=headers, json={"number": num_a, "label": "Personal"})
    assert c1.status_code == 201, c1.text
    assert c1.json()["is_default_cli"] is True

    c2 = client.post("/api/v1/numbers/claim", headers=headers, json={"number": num_b, "label": "Work"})
    assert c2.status_code == 201, c2.text
    assert c2.json()["is_default_cli"] is False

    # Confirm initial active CLI is num_a
    lst1 = client.get("/api/v1/numbers", headers=headers)
    assert lst1.status_code == 200
    assert lst1.json()["active_cli"] == num_a

    # Switch active outbound Caller ID to num_b
    sw = client.post(f"/api/v1/numbers/{c2.json()['id']}/active-cli", headers=headers)
    assert sw.status_code == 200, sw.text
    assert sw.json()["is_default_cli"] is True

    lst2 = client.get("/api/v1/numbers", headers=headers)
    assert lst2.json()["active_cli"] == num_b

    # Verify smart router picks up the switched active CLI automatically
    cid = f"pytest-cli-{suffix}"
    cleanup_registry["call_ids"].append(cid)
    rt = client.get("/api/v1/route/resolve", headers=internal_headers, params={"target": "1002", "caller": acct, "call_id": cid})
    assert rt.status_code == 200
    assert rt.json()["resolved_cli"] == num_b

    # Mark num_a as idle and run pool reclaim helper
    pool = init_pool()
    with pool.connection() as conn:
        conn.execute("UPDATE virtual_numbers SET pool_status = 'idle' WHERE number_e164 = %s", (num_a,))

    rec = client.post("/api/v1/numbers/pool/reclaim", headers=internal_headers, json={"idle_minutes": 60})
    assert rec.status_code == 200
    reclaimed_nums = [r["number_e164"] for r in rec.json()["reclaimed"]]
    assert num_a in reclaimed_nums
    assert num_b not in reclaimed_nums

    pool_state = client.get("/api/v1/numbers/pool", headers=headers)
    assert pool_state.status_code == 200
    assert pool_state.json()["summary"].get("available", 0) >= 1


def test_smart_hybrid_router_enum_and_cdr_cost_logging(client: TestClient, cleanup_registry, internal_headers):
    suffix = uuid.uuid4().hex[:6]
    cid_ip = f"pytest-ip-{suffix}"
    cid_peer = f"pytest-peer-{suffix}"
    cid_carrier = f"pytest-carrier-{suffix}"
    cleanup_registry["call_ids"].extend([cid_ip, cid_peer, cid_carrier])

    # 1. Local internal extension -> ROUTE_FREE_IP (₹0.00/min)
    r_ip = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "1002", "caller": "1001", "call_id": cid_ip},
    )
    assert r_ip.status_code == 200
    body_ip = r_ip.json()
    assert body_ip["route_decision"] == "ROUTE_FREE_IP"
    assert body_ip["cost_per_min_inr"] == 0.0
    assert body_ip["cdr_id"] is not None

    # 2. Simulated peered VoIP network number -> ROUTE_FREE_IP (₹0.00/min)
    r_peer = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+91-9800-000001", "caller": "1001", "call_id": cid_peer},
    )
    assert r_peer.status_code == 200
    body_peer = r_peer.json()
    assert body_peer["callee_normalized"] == "+919800000001"
    assert body_peer["route_decision"] == "ROUTE_FREE_IP"
    assert body_peer["owner_type"] == "peered_voip"
    assert body_peer["cost_per_min_inr"] == 0.0

    # 3. Unregistered mobile number on mock carrier -> ROUTE_MOCK_CARRIER + cost logged
    r_car = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "9999000001", "caller": "1001", "call_id": cid_carrier},
    )
    assert r_car.status_code == 200
    body_car = r_car.json()
    assert body_car["callee_normalized"] == "+919999000001"
    assert body_car["route_decision"] == "ROUTE_MOCK_CARRIER"
    assert body_car["cost_per_min_inr"] > 0.0
    assert body_car["cdr_id"] is not None

    # Finalize carrier call with 120s billed duration -> cost = 2 * rate
    fin = client.post(
        "/api/v1/cdrs/complete",
        headers=internal_headers,
        json={"call_id": cid_carrier, "disposition": "ANSWERED", "duration_sec": 125, "billsec": 120},
    )
    assert fin.status_code == 200, fin.text
    fin_body = fin.json()
    assert fin_body["disposition"] == "ANSWERED"
    assert fin_body["billsec"] == 120
    assert fin_body["estimated_cost_inr"] == pytest.approx(body_car["cost_per_min_inr"] * 2, rel=1e-4)

    # Confirm caller 1001 sees their own CDRs via authenticated JWT
    import os
    login_1001 = client.post("/api/v1/auth/login", json={"identifier": "1001", "password": os.environ["SIP_PASS_1001"]})
    assert login_1001.status_code == 200
    hdrs_1001 = {"Authorization": f"Bearer {login_1001.json()['access_token']}"}
    cdrs = client.get("/api/v1/cdrs", headers=hdrs_1001, params={"limit": 20})
    assert cdrs.status_code == 200
    ids = {row["call_id"] for row in cdrs.json()}
    assert {cid_ip, cid_peer, cid_carrier}.issubset(ids)


def test_phase6_failover_resolution_and_cdr_recording(client: TestClient, cleanup_registry, internal_headers):
    import os
    suffix = uuid.uuid4().hex[:6]
    cid_fo = f"pytest-fo-{suffix}"
    cleanup_registry["call_ids"].append(cid_fo)

    # Resolve hybrid subscriber +918000001002 -> primary ROUTE_FREE_IP + fallback +919999000002
    r = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "+918000001002", "caller": "1001", "call_id": cid_fo},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["primary_route"]["route_decision"] == "ROUTE_FREE_IP"
    assert body["fallback_route"]["route_decision"] == "ROUTE_FAILOVER_CARRIER"
    assert body["fallback_route"]["target"] == "+919999000002"
    assert body["fallback_number"] == "+919999000002"
    assert "reachability" in body

    # Simulate Asterisk triggering instant IP -> Carrier failover
    fo = client.post(
        "/api/v1/cdrs/failover",
        headers=internal_headers,
        json={
            "call_id": cid_fo,
            "reason": "IP_OFFLINE_UNAVAILABLE",
            "fallback_target": "+919999000002",
        },
    )
    assert fo.status_code == 200, fo.text
    fo_body = fo.json()
    assert fo_body["attempted_route"] == "ROUTE_FREE_IP"
    assert fo_body["final_route"] == "ROUTE_FAILOVER_CARRIER"
    assert fo_body["failover_reason"] == "IP_OFFLINE_UNAVAILABLE"
    assert isinstance(fo_body["failover_ms"], int) and fo_body["failover_ms"] >= 0

    # Finalize failover call with 60s billed -> pro-rata cost equals 1 min mock carrier rate
    fin = client.post(
        "/api/v1/cdrs/complete",
        headers=internal_headers,
        json={"call_id": cid_fo, "disposition": "ANSWERED", "duration_sec": 62, "billsec": 60},
    )
    assert fin.status_code == 200, fin.text
    fin_body = fin.json()
    assert fin_body["final_route"] == "ROUTE_FAILOVER_CARRIER"
    assert fin_body["estimated_cost_inr"] == pytest.approx(fin_body["cost_per_min_inr"], rel=1e-4)

    # Confirm by-call-id endpoint returns exact record for authenticated owner
    login_1001 = client.post("/api/v1/auth/login", json={"identifier": "1001", "password": os.environ["SIP_PASS_1001"]})
    assert login_1001.status_code == 200
    hdrs_1001 = {"Authorization": f"Bearer {login_1001.json()['access_token']}"}
    by_id = client.get(f"/api/v1/cdrs/by-call-id/{cid_fo}", headers=hdrs_1001)
    assert by_id.status_code == 200
    assert by_id.json()["failover_reason"] == "IP_OFFLINE_UNAVAILABLE"
