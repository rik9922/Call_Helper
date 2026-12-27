"""Unit & security tests for Gate 8 — ARI Stasis Active-Call Continuity Rescue (DEF-13)."""

from __future__ import annotations

from decimal import Decimal
import uuid

from fastapi.testclient import TestClient
import pytest

from app.ari_continuity import compute_split_leg_cost
from app.db import init_pool
from app.main import app
from app.router_logic import complete_cdr


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


def test_compute_split_leg_cost_charges_carrier_leg_only():
    res = compute_split_leg_cost(12, 6, Decimal("0.3500"))
    assert res["ip_billsec"] == 12
    assert res["carrier_billsec"] == 6
    assert res["total_billsec"] == 18
    assert res["ip_cost_inr"] == Decimal("0.0000")
    assert res["carrier_cost_inr"] == Decimal("0.0350")
    assert res["total_cost_inr"] == Decimal("0.0350")

    zero_car = compute_split_leg_cost(20, 0, Decimal("0.3500"))
    assert zero_car["total_cost_inr"] == Decimal("0.0000")


def test_complete_cdr_carrier_billsec_override():
    cid = f"g8-split-{uuid.uuid4().hex[:8]}"
    pool = init_pool()
    with pool.connection() as conn:
        try:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO call_detail_records (
                        call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                        route_decision, attempted_route, final_route, sip_target,
                        cost_per_min_inr, estimated_cost_inr, disposition, metadata
                    )
                    VALUES (%s, '1001', '+918000001001', '+918000001002', '+918000001002',
                            'ROUTE_FAILOVER_CARRIER', 'ROUTE_FREE_IP', 'ROUTE_FAILOVER_CARRIER',
                            'sip:+919999000002@kamailio-trunk', 0.3500, 0.3500, 'ROUTED', '{}'::jsonb)
                    """,
                    (cid,),
                )
                updated = complete_cdr(
                    conn,
                    cid,
                    "ANSWERED",
                    18,
                    18,
                    carrier_billsec_override=6,
                    extra_metadata={"ari_rescued": True, "ip_billsec": 12, "carrier_billsec": 6},
                )
                assert updated is not None
                assert updated["billsec"] == 18
                # Pro-rata strictly on 6s carrier leg, NOT 18s total billsec!
                assert Decimal(str(updated["estimated_cost_inr"])) == Decimal("0.0350")
                assert updated["metadata"]["ari_rescued"] is True
                assert updated["metadata"]["ip_billsec"] == 12
        finally:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))


def test_continuity_endpoints_require_internal_token(client: TestClient):
    assert client.get("/api/v1/continuity/status").status_code in (401, 403)
    assert client.post("/api/v1/continuity/rescue/missing").status_code in (401, 403)


def test_cdr_legs_endpoint_auth_and_idor_isolation(client: TestClient, invite_code: str):
    assert client.get("/api/v1/cdrs/some-call/legs").status_code == 401

    a_acct = f"g8a_{uuid.uuid4().hex[:6]}"
    b_acct = f"g8b_{uuid.uuid4().hex[:6]}"
    cid = f"g8-legs-{uuid.uuid4().hex[:8]}"
    sid = f"cs_ari_{uuid.uuid4().hex[:10]}"
    pool = init_pool()
    try:
        ra = client.post(
            "/api/v1/auth/register",
            json={"account_code": a_acct, "display_name": "G8 A", "password": "strong-test-password", "invite_code": invite_code},
        )
        rb = client.post(
            "/api/v1/auth/register",
            json={"account_code": b_acct, "display_name": "G8 B", "password": "strong-test-password", "invite_code": invite_code},
        )
        assert ra.status_code == 201 and rb.status_code == 201
        ha = {"Authorization": f"Bearer {ra.json()['access_token']}"}
        hb = {"Authorization": f"Bearer {rb.json()['access_token']}"}

        with pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO call_sessions (call_session_id, caller_account, callee_account, signaling_mode, disposition)
                    VALUES (%s, %s, '1002', 'ari_stasis', 'ANSWERED')
                    """,
                    (sid, a_acct),
                )
                conn.execute(
                    """
                    INSERT INTO call_legs (leg_id, call_session_id, leg_type, channel_id, route_decision, billsec, cost_inr, disposition)
                    VALUES (%s, %s, 'ip_webrtc', 'chan-b', 'ROUTE_FREE_IP', 10, 0.0000, 'RESCUED_DROP'),
                           (%s, %s, 'pstn_fallback', 'chan-c', 'ROUTE_FAILOVER_CARRIER', 6, 0.0350, 'ANSWERED')
                    """,
                    (f"ip_{sid}", sid, f"fb_{sid}", sid),
                )
                conn.execute(
                    """
                    INSERT INTO call_cel_events (call_session_id, event_type, channel_id)
                    VALUES (%s, 'BRIDGE_ACTIVE_IP', 'chan-b'), (%s, 'BACKUP_LEG_BRIDGED', 'chan-c')
                    """,
                    (sid, sid),
                )
                conn.execute(
                    """
                    INSERT INTO call_detail_records (
                        call_id, caller_account, caller_cli, callee_raw, callee_normalized,
                        route_decision, attempted_route, final_route, sip_target,
                        cost_per_min_inr, estimated_cost_inr, disposition, billsec, metadata
                    )
                    VALUES (%s, %s, %s, '1002', '1002', 'ROUTE_FAILOVER_CARRIER', 'ROUTE_FREE_IP',
                            'ROUTE_FAILOVER_CARRIER', 'sip:+919999000002@kamailio-trunk',
                            0.3500, 0.0350, 'ANSWERED', 16, %s::jsonb)
                    """,
                    (cid, a_acct, a_acct, f'{{"call_session_id":"{sid}","ari_rescued":true,"ip_billsec":10,"carrier_billsec":6}}'),
                )

        ok = client.get(f"/api/v1/cdrs/{cid}/legs", headers=ha)
        assert ok.status_code == 200, ok.text
        data = ok.json()
        assert data["call_session_id"] == sid
        assert len(data["legs"]) == 2
        assert len(data["cel_events"]) == 2
        assert data["split_summary"]["ip_billsec"] == 10
        assert data["split_summary"]["carrier_billsec"] == 6
        assert data["split_summary"]["ip_cost_inr"] == 0.0
        assert data["split_summary"]["carrier_cost_inr"] == 0.035

        # Cross-user IDOR denied
        assert client.get(f"/api/v1/cdrs/{cid}/legs", headers=hb).status_code == 403
        # Missing CDR returns 404
        assert client.get("/api/v1/cdrs/does-not-exist/legs", headers=ha).status_code == 404
    finally:
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_cel_events WHERE call_session_id = %s", (sid,))
                conn.execute("DELETE FROM call_legs WHERE call_session_id = %s", (sid,))
                conn.execute("DELETE FROM call_sessions WHERE call_session_id = %s", (sid,))
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))
                for acct in (a_acct, b_acct):
                    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                    conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))
