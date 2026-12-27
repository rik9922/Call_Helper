"""Gate 7 — Deterministic Adaptive Path-Selection FSM & EWMA Quality Monitor (DOC-06).

Zero ML/LLM inside the switching loop:
  - Hard-gate filtering (reachable, security_ok, destination_compat, policy_allowed).
  - Deterministic weighted scoring favoring zero-carrier-cost & lowest RTT/loss/jitter.
  - Anti-thrashing hysteresis:
      * 3 consecutive 1s EWMA samples exceeding loss>5% OR RTT>350ms OR jitter>50ms -> DEGRADED switch-down.
      * 5 consecutive clean samples -> recover state to HEALTHY.
      * 15 consecutive clean samples -> migrate up to a cheaper/higher-priority path.
      * Immediate hard-drop on network_lost or rtp_silence_ms >= 2500.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import json
import threading
from typing import Any

from psycopg import Connection

PATH_PRIORITY: dict[str, int] = {
    "lan_p2p": 1,
    "direct_ip": 2,
    "turn_relay": 3,
    "authorized_pstn": 4,
}

TIER_BASE_PENALTY: dict[str, float] = {
    "lan_p2p": 0.0,
    "direct_ip": 10.0,
    "turn_relay": 35.0,
    "authorized_pstn": 200.0,
}

EWMA_ALPHA = 0.35
DEGRADE_LOSS_PCT = 5.0
DEGRADE_RTT_MS = 350.0
DEGRADE_JITTER_MS = 50.0
CLEAN_LOSS_PCT = 3.0
CLEAN_RTT_MS = 250.0
CLEAN_JITTER_MS = 35.0
DEGRADE_CONSECUTIVE_REQUIRED = 3
DEGRADED_RECOVER_CLEAN_REQUIRED = 5
UPGRADE_STABILITY_REQUIRED = 15
HARD_DROP_SILENCE_MS = 2500


@dataclass
class PathCandidate:
    path_tier: str
    reachable: bool = True
    ewma_rtt_ms: float = 0.0
    ewma_loss_pct: float = 0.0
    ewma_jitter_ms: float = 0.0
    marginal_cost_inr: float = 0.0
    security_ok: bool = True
    battery_penalty: float = 0.0
    destination_compat: bool = True
    policy_allowed: bool = True


@dataclass
class FsmStepResult:
    active_path: str
    fsm_state: str
    transitioned: bool
    from_path: str
    to_path: str
    trigger_metric: str
    ewma: dict[str, float]
    ranked_candidates: list[dict[str, Any]]
    score_snapshot: dict[str, Any]
    transition_ms: int = 0


def rank_candidates(candidates: list[PathCandidate]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    survivors: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    for c in candidates:
        reasons: list[str] = []
        if not c.reachable:
            reasons.append("unreachable")
        if not c.security_ok:
            reasons.append("security_gate_failed")
        if not c.destination_compat:
            reasons.append("destination_incompatible")
        if not c.policy_allowed:
            reasons.append("policy_blocked")
        if reasons:
            rejected.append({"path_tier": c.path_tier, "reasons": ",".join(reasons)})
            continue
        base = TIER_BASE_PENALTY.get(c.path_tier, 100.0)
        prio = PATH_PRIORITY.get(c.path_tier, 99)
        score = (
            base
            + (c.marginal_cost_inr * 100.0)
            + (c.ewma_loss_pct * 8.0)
            + (c.ewma_rtt_ms * 0.08)
            + (c.ewma_jitter_ms * 0.5)
            + (c.battery_penalty * 5.0)
        )
        survivors.append(
            {
                "path_tier": c.path_tier,
                "priority": prio,
                "score": round(score, 3),
                "marginal_cost_inr": c.marginal_cost_inr,
                "battery_penalty": c.battery_penalty,
                "ewma_rtt_ms": round(c.ewma_rtt_ms, 2),
                "ewma_loss_pct": round(c.ewma_loss_pct, 2),
                "ewma_jitter_ms": round(c.ewma_jitter_ms, 2),
            }
        )
    survivors.sort(key=lambda x: (x["score"], x["battery_penalty"], x["priority"]))
    snapshot = {
        "survivors": survivors,
        "rejected": rejected,
    }
    return survivors, snapshot


@dataclass
class AdaptivePathFsm:
    active_path: str = "direct_ip"
    state: str = "HEALTHY"
    ewma_rtt_ms: float | None = None
    ewma_loss_pct: float | None = None
    ewma_jitter_ms: float | None = None
    bad_streak: int = 0
    clean_streak: int = 0
    upgrade_candidate: str | None = None
    upgrade_streak: int = 0
    transitions: list[dict[str, Any]] = field(default_factory=list)

    def _update_ewma(self, rtt_ms: float, loss_pct: float, jitter_ms: float) -> dict[str, float]:
        if self.ewma_rtt_ms is None:
            self.ewma_rtt_ms = float(rtt_ms)
            self.ewma_loss_pct = float(loss_pct)
            self.ewma_jitter_ms = float(jitter_ms)
        else:
            self.ewma_rtt_ms = EWMA_ALPHA * float(rtt_ms) + (1.0 - EWMA_ALPHA) * self.ewma_rtt_ms
            self.ewma_loss_pct = EWMA_ALPHA * float(loss_pct) + (1.0 - EWMA_ALPHA) * self.ewma_loss_pct
            self.ewma_jitter_ms = EWMA_ALPHA * float(jitter_ms) + (1.0 - EWMA_ALPHA) * self.ewma_jitter_ms
        return {
            "ewma_rtt_ms": round(self.ewma_rtt_ms, 2),
            "ewma_loss_pct": round(self.ewma_loss_pct, 2),
            "ewma_jitter_ms": round(self.ewma_jitter_ms, 2),
        }

    def step(
        self,
        *,
        rtt_ms: float = 0.0,
        loss_pct: float = 0.0,
        jitter_ms: float = 0.0,
        candidates: list[PathCandidate],
        network_lost: bool = False,
        rtp_silence_ms: int = 0,
        transition_ms: int = 0,
    ) -> FsmStepResult:
        ewma = self._update_ewma(rtt_ms, loss_pct, jitter_ms)
        ranked, snapshot = rank_candidates(candidates)
        snapshot["ewma"] = ewma
        snapshot["bad_streak"] = self.bad_streak
        snapshot["clean_streak"] = self.clean_streak
        snapshot["upgrade_streak"] = self.upgrade_streak

        prev_path = self.active_path
        transitioned = False
        trigger_metric = ""

        # 1. Immediate hard drop (network_lost or RTP silence >= 2500 ms)
        if network_lost or rtp_silence_ms >= HARD_DROP_SILENCE_MS:
            self.bad_streak = 0
            self.clean_streak = 0
            self.upgrade_candidate = None
            self.upgrade_streak = 0
            alt = next((r["path_tier"] for r in ranked if r["path_tier"] != prev_path), None)
            target = alt or (ranked[0]["path_tier"] if ranked else prev_path)
            if self.state in ("ICE_RESTART", "TURN_TLS_FALLBACK", "ARI_RESCUE") and target == prev_path:
                return FsmStepResult(
                    active_path=self.active_path,
                    fsm_state=self.state,
                    transitioned=False,
                    from_path=prev_path,
                    to_path=self.active_path,
                    trigger_metric="",
                    ewma=ewma,
                    ranked_candidates=ranked,
                    score_snapshot=snapshot,
                    transition_ms=max(0, int(transition_ms)),
                )
            trigger_metric = "network_lost" if network_lost else f"rtp_silence_ms={rtp_silence_ms}>={HARD_DROP_SILENCE_MS}"
            if target == "authorized_pstn":
                self.state = "ARI_RESCUE"
            elif target == "turn_relay":
                self.state = "TURN_TLS_FALLBACK"
            else:
                self.state = "ICE_RESTART"
            self.active_path = target
            transitioned = True
            return FsmStepResult(
                active_path=self.active_path,
                fsm_state=self.state,
                transitioned=transitioned,
                from_path=prev_path,
                to_path=target,
                trigger_metric=trigger_metric,
                ewma=ewma,
                ranked_candidates=ranked,
                score_snapshot=snapshot,
                transition_ms=max(0, int(transition_ms)),
            )

        is_bad = (
            ewma["ewma_loss_pct"] > DEGRADE_LOSS_PCT
            or ewma["ewma_rtt_ms"] > DEGRADE_RTT_MS
            or ewma["ewma_jitter_ms"] > DEGRADE_JITTER_MS
        )
        is_clean = (
            ewma["ewma_loss_pct"] <= CLEAN_LOSS_PCT
            and ewma["ewma_rtt_ms"] <= CLEAN_RTT_MS
            and ewma["ewma_jitter_ms"] <= CLEAN_JITTER_MS
        )

        # 2. Degradation hysteresis (3 consecutive 1s bad samples)
        if is_bad:
            self.bad_streak += 1
            self.clean_streak = 0
            self.upgrade_candidate = None
            self.upgrade_streak = 0
            if self.bad_streak >= DEGRADE_CONSECUTIVE_REQUIRED:
                alt = next((r["path_tier"] for r in ranked if r["path_tier"] != prev_path), prev_path)
                reasons = []
                if ewma["ewma_loss_pct"] > DEGRADE_LOSS_PCT:
                    reasons.append(f"ewma_loss={ewma['ewma_loss_pct']}%>{DEGRADE_LOSS_PCT}%")
                if ewma["ewma_rtt_ms"] > DEGRADE_RTT_MS:
                    reasons.append(f"ewma_rtt={ewma['ewma_rtt_ms']}ms>{DEGRADE_RTT_MS}ms")
                if ewma["ewma_jitter_ms"] > DEGRADE_JITTER_MS:
                    reasons.append(f"ewma_jitter={ewma['ewma_jitter_ms']}ms>{DEGRADE_JITTER_MS}ms")
                trigger_metric = f"{';'.join(reasons)} ({self.bad_streak}/{DEGRADE_CONSECUTIVE_REQUIRED}s)"
                self.bad_streak = 0
                if alt != prev_path or self.state != "DEGRADED":
                    self.state = "DEGRADED"
                    self.active_path = alt
                    transitioned = True
            return FsmStepResult(
                active_path=self.active_path,
                fsm_state=self.state,
                transitioned=transitioned,
                from_path=prev_path,
                to_path=self.active_path,
                trigger_metric=trigger_metric,
                ewma=ewma,
                ranked_candidates=ranked,
                score_snapshot=snapshot,
                transition_ms=max(0, int(transition_ms)),
            )

        self.bad_streak = 0

        # 3. Clean recovery & 15s switch-up hysteresis
        if is_clean:
            self.clean_streak += 1
            if self.state in ("DEGRADED", "ICE_RESTART", "TURN_TLS_FALLBACK") and self.clean_streak >= DEGRADED_RECOVER_CLEAN_REQUIRED:
                self.state = "HEALTHY"
                transitioned = True
                trigger_metric = f"recovered_clean ({self.clean_streak}s)"

            cur_prio = PATH_PRIORITY.get(self.active_path, 99)
            top = ranked[0]["path_tier"] if ranked else self.active_path
            top_prio = PATH_PRIORITY.get(top, 99)
            if top != self.active_path and top_prio < cur_prio:
                if self.upgrade_candidate == top:
                    self.upgrade_streak += 1
                else:
                    self.upgrade_candidate = top
                    self.upgrade_streak = 1
                if self.upgrade_streak >= UPGRADE_STABILITY_REQUIRED:
                    self.active_path = top
                    self.state = "HEALTHY"
                    self.upgrade_candidate = None
                    self.upgrade_streak = 0
                    transitioned = True
                    trigger_metric = f"stability_{UPGRADE_STABILITY_REQUIRED}s_ok"
            else:
                self.upgrade_candidate = None
                self.upgrade_streak = 0
        else:
            # Neutral band (e.g. 3% < loss <= 5%): holds current path/state with zero flapping
            self.clean_streak = 0
            self.upgrade_candidate = None
            self.upgrade_streak = 0

        return FsmStepResult(
            active_path=self.active_path,
            fsm_state=self.state,
            transitioned=transitioned,
            from_path=prev_path,
            to_path=self.active_path,
            trigger_metric=trigger_metric,
            ewma=ewma,
            ranked_candidates=ranked,
            score_snapshot=snapshot,
            transition_ms=max(0, int(transition_ms)),
        )


class FsmRegistry:
    """Thread-safe bounded LRU registry of per-session FSM instances."""

    def __init__(self, max_sessions: int = 500) -> None:
        self._max = max_sessions
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[str, str], AdaptivePathFsm] = OrderedDict()

    def get_or_create(self, account_code: str, call_session_id: str, initial_path: str = "direct_ip") -> AdaptivePathFsm:
        key = (account_code, call_session_id)
        with self._lock:
            fsm = self._items.get(key)
            if fsm is not None:
                self._items.move_to_end(key)
                return fsm
            fsm = AdaptivePathFsm(active_path=initial_path)
            self._items[key] = fsm
            while len(self._items) > self._max:
                self._items.popitem(last=False)
            return fsm

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


fsm_registry = FsmRegistry()


def insert_path_transition(
    conn: Connection,
    *,
    call_session_id: str,
    account_code: str,
    from_path: str,
    to_path: str,
    fsm_state: str,
    trigger_metric: str,
    score_snapshot: dict[str, Any] | None = None,
    transition_ms: int = 0,
    outcome: str = "APPLIED",
) -> dict[str, Any]:
    row = conn.execute(
        """
        INSERT INTO path_transition_events (
            call_session_id, account_code, from_path, to_path,
            fsm_state, trigger_metric, score_snapshot, transition_ms, outcome
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        RETURNING id, call_session_id, account_code, from_path, to_path,
                  fsm_state, trigger_metric, score_snapshot, transition_ms, outcome, created_at
        """,
        (
            call_session_id[:64],
            account_code[:64],
            from_path[:32],
            to_path[:32],
            fsm_state[:32],
            trigger_metric[:160],
            json.dumps(score_snapshot or {}),
            max(0, int(transition_ms)),
            outcome[:32],
        ),
    ).fetchone()
    return dict(row)
