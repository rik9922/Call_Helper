"""Pytest suite for Gate 5 — Unified JSON/WSS Signaling Gateway (ADR-01)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.db import init_pool
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


def _register_temp(client: TestClient, invite_code: str, prefix: str):
    acct = f"{prefix}_{uuid.uuid4().hex[:6]}"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "account_code": acct,
            "display_name": f"Gate5 {acct}",
            "password": "strong-test-password",
            "invite_code": invite_code,
        },
    )
    assert reg.status_code == 201, reg.text
    return acct, reg.json()["access_token"]


def _cleanup(accts: list[str], session_ids: list[str]):
    pool = init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            for sid in session_ids:
                conn.execute("DELETE FROM call_legs WHERE call_session_id = %s", (sid,))
                conn.execute("DELETE FROM call_sessions WHERE call_session_id = %s", (sid,))
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (sid,))
            for acct in accts:
                conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))


def test_signal_ws_rejects_unauth_and_query_token(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/v1/ws/signal?token=forbidden") as ws:
            ws.receive_json()
    assert exc.value.code == 4401

    with pytest.raises(WebSocketDisconnect) as exc2:
        with client.websocket_connect("/api/v1/ws/signal") as ws:
            ws.send_json({"type": "ping", "version": 1})
            ws.receive_json()
    assert exc2.value.code == 4401


def test_signal_ws_full_lifecycle_cancel_and_idor_guard(client: TestClient, invite_code: str):
    a_acct, a_jwt = _register_temp(client, invite_code, "g5a")
    b_acct, b_jwt = _register_temp(client, invite_code, "g5b")
    c_acct, c_jwt = _register_temp(client, invite_code, "g5c")
    session_ids: list[str] = []
    try:
        # Verify sip-credentials now point to Kamailio :8443 + signal :8444 + turns:
        creds = client.get(
            "/api/v1/auth/sip-credentials?host=192.168.1.38",
            headers={"Authorization": f"Bearer {a_jwt}"},
        )
        assert creds.status_code == 200
        body = creds.json()
        assert body["wss_url"] == "wss://192.168.1.38:8443/ws"
        assert body["signal_wss_url"] == "wss://192.168.1.38:8444/api/v1/ws/signal"
        assert any(s["urls"].startswith("turns:") for s in body["ice_servers"])

        with client.websocket_connect(
            "/api/v1/ws/signal",
            headers={"Authorization": f"Bearer {a_jwt}"},
        ) as ws_a, client.websocket_connect("/api/v1/ws/signal") as ws_b:
            reg_a = ws_a.receive_json()
            assert reg_a["type"] == "registered" and reg_a["account_code"] == a_acct
            assert any(s["urls"].startswith("turns:") for s in reg_a["ice_servers"])

            # First-frame auth for B
            ws_b.send_json({"type": "auth", "token": b_jwt})
            reg_b = ws_b.receive_json()
            assert reg_b["type"] == "registered" and reg_b["account_code"] == b_acct

            # Ping/pong
            ws_a.send_json({"type": "ping", "version": 1})
            assert ws_a.receive_json()["type"] == "pong"

            # Check online endpoint
            online = client.get(
                "/api/v1/signal/online",
                headers={"Authorization": f"Bearer {a_jwt}"},
            )
            assert online.status_code == 200 and online.json()["connected_sockets"] == 1

            # 1. Full call lifecycle: offer -> answer -> ice_candidate -> ice_restart -> hangup
            sid1 = f"cs_full_{uuid.uuid4().hex[:8]}"
            session_ids.append(sid1)
            ws_a.send_json(
                {
                    "type": "call_offer",
                    "version": 1,
                    "call_session_id": sid1,
                    "to_peer_id": b_acct,
                    "payload": {"sdp": "v=0\r\n", "path_tier": "direct_ip"},
                }
            )
            assert ws_b.receive_json()["type"] == "call_offer"
            assert ws_a.receive_json()["type"] == "ringing"

            # Cross-user IDOR injection blocked
            with client.websocket_connect(
                "/api/v1/ws/signal",
                headers={"Authorization": f"Bearer {c_jwt}"},
            ) as ws_c:
                assert ws_c.receive_json()["type"] == "registered"
                ws_c.send_json(
                    {
                        "type": "ice_restart",
                        "version": 1,
                        "call_session_id": sid1,
                        "payload": {"sdp": "v=0\r\nevil"},
                    }
                )
                err = ws_c.receive_json()
                assert err["type"] == "error" and err["code"] == "FORBIDDEN_SESSION"

            ws_b.send_json(
                {
                    "type": "call_answer",
                    "version": 1,
                    "call_session_id": sid1,
                    "payload": {"sdp": "v=0\r\nans"},
                }
            )
            assert ws_a.receive_json()["type"] == "call_answer"

            ws_a.send_json(
                {
                    "type": "ice_candidate",
                    "version": 1,
                    "call_session_id": sid1,
                    "payload": {"candidate": "candidate:1 1 UDP 2130706431 192.168.1.38 50000 typ host"},
                }
            )
            assert ws_b.receive_json()["type"] == "ice_candidate"

            ws_a.send_json(
                {
                    "type": "ice_restart",
                    "version": 1,
                    "call_session_id": sid1,
                    "payload": {"sdp": "v=0\r\nrestart"},
                }
            )
            assert ws_b.receive_json()["type"] == "ice_restart"

            ws_a.send_json({"type": "telemetry", "version": 1, "call_session_id": sid1, "payload": {"rtt_ms": 12.3}})
            ws_a.send_json({"type": "hangup", "version": 1, "call_session_id": sid1})
            assert ws_b.receive_json()["type"] == "hangup"

            # 2. Early CANCEL lifecycle
            sid2 = f"cs_can_{uuid.uuid4().hex[:8]}"
            session_ids.append(sid2)
            ws_a.send_json(
                {
                    "type": "call_offer",
                    "version": 1,
                    "call_session_id": sid2,
                    "to_peer_id": b_acct,
                    "payload": {"sdp": "v=0\r\n"},
                }
            )
            assert ws_b.receive_json()["type"] == "call_offer"
            assert ws_a.receive_json()["type"] == "ringing"

            ws_a.send_json({"type": "cancel", "version": 1, "call_session_id": sid2})
            assert ws_b.receive_json()["type"] == "cancel"

            # 3. Offline target returns peer_offline
            sid3 = f"cs_off_{uuid.uuid4().hex[:8]}"
            session_ids.append(sid3)
            ws_a.send_json(
                {
                    "type": "call_offer",
                    "version": 1,
                    "call_session_id": sid3,
                    "to_peer_id": c_acct,  # C disconnected
                    "payload": {"sdp": "v=0\r\n"},
                }
            )
            off = ws_a.receive_json()
            assert off["type"] == "peer_offline"
            assert off["fallback_recommended"] == "sip_or_failover"

        pool = init_pool()
        with pool.connection() as conn:
            s1 = conn.execute(
                "SELECT disposition, cost_per_min_inr FROM call_detail_records WHERE call_id = %s",
                (sid1,),
            ).fetchone()
            assert s1 and s1["disposition"] == "ANSWERED" and float(s1["cost_per_min_inr"]) == 0.0
            s2 = conn.execute(
                "SELECT disposition FROM call_sessions WHERE call_session_id = %s",
                (sid2,),
            ).fetchone()
            assert s2 and s2["disposition"] == "CANCELLED"
            cdr2 = conn.execute(
                "SELECT disposition FROM call_detail_records WHERE call_id = %s",
                (sid2,),
            ).fetchone()
            assert cdr2 and cdr2["disposition"] == "FAILED"
            leg1 = conn.execute(
                "SELECT disposition FROM call_legs WHERE call_session_id = %s",
                (sid1,),
            ).fetchone()
            assert leg1 and leg1["disposition"] == "ANSWERED"
            s3 = conn.execute(
                "SELECT disposition FROM call_detail_records WHERE call_id = %s",
                (sid3,),
            ).fetchone()
            assert s3 and s3["disposition"] == "NO_ANSWER"
    finally:
        _cleanup([a_acct, b_acct, c_acct], session_ids)
