"""Pytest suite for Gate 7 — Deterministic Adaptive Path-Selection FSM & Transition Audit Log."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.main import app
from app.path_fsm import AdaptivePathFsm, PathCandidate, fsm_registry, rank_candidates


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as tc:
        yield tc


@pytest.fixture(autouse=True)
def _reset_registry():
    fsm_registry.clear()
    yield
    fsm_registry.clear()


def _base_candidates(active_loss: float = 0.2) -> list[PathCandidate]:
    return [
        PathCandidate(path_tier="lan_p2p", reachable=False, security_ok=True),
        PathCandidate(path_tier="direct_ip", reachable=True, ewma_rtt_ms=18.0, ewma_loss_pct=active_loss, ewma_jitter_ms=5.0, marginal_cost_inr=0.0),
        PathCandidate(path_tier="turn_relay", reachable=True, ewma_rtt_ms=32.0, ewma_loss_pct=0.2, ewma_jitter_ms=9.0, marginal_cost_inr=0.01),
        PathCandidate(path_tier="authorized_pstn", reachable=True, ewma_rtt_ms=90.0, ewma_loss_pct=0.1, ewma_jitter_ms=12.0, marginal_cost_inr=0.35, policy_allowed=False),
    ]


def test_hard_gate_filter_and_deterministic_ranking():
    cands = [
        PathCandidate(path_tier="lan_p2p", reachable=True, security_ok=False),
        PathCandidate(path_tier="authorized_pstn", reachable=True, policy_allowed=False, marginal_cost_inr=0.35),
        PathCandidate(path_tier="turn_relay", reachable=True, ewma_rtt_ms=25.0, ewma_loss_pct=0.1, marginal_cost_inr=0.01),
        PathCandidate(path_tier="direct_ip", reachable=True, ewma_rtt_ms=15.0, ewma_loss_pct=0.1, marginal_cost_inr=0.0),
    ]
    ranked, snap = rank_candidates(cands)
    assert [r["path_tier"] for r in ranked] == ["direct_ip", "turn_relay"]
    rejected = {r["path_tier"]: r["reasons"] for r in snap["rejected"]}
    assert "security_gate_failed" in rejected["lan_p2p"]
    assert "policy_blocked" in rejected["authorized_pstn"]


def test_oscillatory_4_to_6_pct_loss_causes_zero_flapping():
    fsm = AdaptivePathFsm(active_path="direct_ip")
    pattern = [4.0, 5.8, 4.2, 6.0]
    transitions = 0
    for i in range(60):
        res = fsm.step(
            rtt_ms=40.0,
            loss_pct=pattern[i % len(pattern)],
            jitter_ms=10.0,
            candidates=_base_candidates(active_loss=pattern[i % len(pattern)]),
        )
        if res.transitioned:
            transitions += 1
    assert transitions == 0, f"Expected 0 ping-pong switches under 4-6% oscillation, got {transitions}"


def test_sustained_degradation_switches_on_sample_3():
    fsm = AdaptivePathFsm(active_path="direct_ip")
    cands = _base_candidates(active_loss=8.5)
    r1 = fsm.step(rtt_ms=50.0, loss_pct=8.5, jitter_ms=12.0, candidates=cands)
    r2 = fsm.step(rtt_ms=50.0, loss_pct=8.5, jitter_ms=12.0, candidates=cands)
    r3 = fsm.step(rtt_ms=50.0, loss_pct=8.5, jitter_ms=12.0, candidates=cands)
    assert not r1.transitioned and not r2.transitioned
    assert r3.transitioned is True
    assert r3.from_path == "direct_ip"
    assert r3.to_path == "turn_relay"
    assert r3.fsm_state == "DEGRADED"
    assert "ewma_loss=" in r3.trigger_metric


def test_upgrade_hysteresis_requires_15_stable_seconds():
    fsm = AdaptivePathFsm(active_path="turn_relay", state="HEALTHY")
    cands = _base_candidates(active_loss=0.1)
    for i in range(1, 15):
        r = fsm.step(rtt_ms=20.0, loss_pct=0.1, jitter_ms=4.0, candidates=cands)
        assert not r.transitioned, f"Upgraded prematurely on sample {i}"
        assert r.active_path == "turn_relay"
    r15 = fsm.step(rtt_ms=20.0, loss_pct=0.1, jitter_ms=4.0, candidates=cands)
    assert r15.transitioned is True
    assert r15.from_path == "turn_relay"
    assert r15.to_path == "direct_ip"
    assert r15.trigger_metric == "stability_15s_ok"


def test_immediate_hard_drop_on_network_lost_and_rtp_silence():
    fsm = AdaptivePathFsm(active_path="direct_ip")
    r1 = fsm.step(rtt_ms=20.0, loss_pct=0.0, jitter_ms=2.0, candidates=_base_candidates(), network_lost=True)
    assert r1.transitioned and r1.fsm_state == "TURN_TLS_FALLBACK" and r1.trigger_metric == "network_lost"

    fsm2 = AdaptivePathFsm(active_path="direct_ip")
    r2 = fsm2.step(rtt_ms=20.0, loss_pct=0.0, jitter_ms=2.0, candidates=_base_candidates(), rtp_silence_ms=2600)
    assert r2.transitioned and "rtp_silence_ms=2600" in r2.trigger_metric


def test_sustained_rtp_silence_no_spurious_recovery_or_spam():
    fsm = AdaptivePathFsm(active_path="direct_ip")
    only_direct = [
        PathCandidate(path_tier="direct_ip", reachable=True, ewma_rtt_ms=0.0, ewma_loss_pct=0.0),
    ]
    results = [
        fsm.step(rtt_ms=0.0, loss_pct=0.0, jitter_ms=0.0, candidates=only_direct, rtp_silence_ms=s)
        for s in (3000, 4000, 5000, 6000, 7000)
    ]
    assert results[0].transitioned is True
    assert results[0].fsm_state == "ICE_RESTART"
    for r in results[1:]:
        assert r.transitioned is False
        assert r.fsm_state == "ICE_RESTART"


def test_path_api_auth_persistence_and_idor_isolation(client: TestClient, invite_code: str):
    # Unauthenticated requests rejected 401
    assert client.get("/api/v1/path/transitions").status_code == 401
    assert client.post("/api/v1/path/evaluate", json={"call_session_id": "s1", "candidates": []}).status_code == 401

    a_acct = f"g7a_{uuid.uuid4().hex[:6]}"
    b_acct = f"g7b_{uuid.uuid4().hex[:6]}"
    sid = f"cs_g7_{uuid.uuid4().hex[:8]}"
    try:
        reg_a = client.post(
            "/api/v1/auth/register",
            json={"account_code": a_acct, "display_name": "G7 A", "password": "strong-test-password", "invite_code": invite_code},
        )
        reg_b = client.post(
            "/api/v1/auth/register",
            json={"account_code": b_acct, "display_name": "G7 B", "password": "strong-test-password", "invite_code": invite_code},
        )
        assert reg_a.status_code == 201 and reg_b.status_code == 201
        ha = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        hb = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

        # Record a hard-drop evaluation for A -> persists to path_transition_events
        ev = client.post(
            "/api/v1/path/evaluate",
            headers=ha,
            json={
                "call_session_id": sid,
                "active_path": "direct_ip",
                "rtt_ms": 22.0,
                "loss_pct": 0.0,
                "jitter_ms": 4.0,
                "network_lost": True,
                "candidates": [
                    {"path_tier": "direct_ip", "reachable": True},
                    {"path_tier": "turn_relay", "reachable": True, "marginal_cost_inr": 0.01},
                ],
            },
        )
        assert ev.status_code == 200, ev.text
        assert ev.json()["transitioned"] is True

        # Direct client POST for A
        rec = client.post(
            "/api/v1/path/transitions",
            headers=ha,
            json={
                "call_session_id": sid,
                "from_path": "turn_relay",
                "to_path": "direct_ip",
                "fsm_state": "HEALTHY",
                "trigger_metric": "ice_restart_complete",
                "transition_ms": 1420,
            },
        )
        assert rec.status_code == 201, rec.text

        rows_a = client.get("/api/v1/path/transitions", headers=ha, params={"call_session_id": sid})
        assert rows_a.status_code == 200
        assert len(rows_a.json()["transitions"]) == 2

        # Cross-user IDOR: User B sees ZERO of User A's transitions
        rows_b = client.get("/api/v1/path/transitions", headers=hb, params={"call_session_id": sid})
        assert rows_b.status_code == 200
        assert rows_b.json()["transitions"] == []
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM path_transition_events WHERE account_code IN (%s, %s)", (a_acct, b_acct))
                for acct in (a_acct, b_acct):
                    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM ps_auths WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM ps_aors WHERE id = %s", (acct,))
                    conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acct,))
                    conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acct,))
