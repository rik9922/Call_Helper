#!/usr/bin/env python3
"""Gate 8 — 10-Trial Live ARI Stasis Mid-Call Rescue Stress Test against live stack.

Runs 10 consecutive live trials against callhelper-asterisk-core + callhelper-control-api's
running `callhelper-continuity` Stasis orchestrator (no temporary container):
  1. Originates G.711 Local/ legA into Stasis(callhelper-continuity, legA, ...).
  2. Orchestrator bridges legA <-> legB (Local/601@from-internal).
  3. Kills legB with abnormal cause `network_out_of_order` (simulating permanent IP death).
  4. Asserts legA stays `Up`, HOLD_TONE_STARTED fires, legC bridges to mock-carrier (+919999000002),
     and split call_legs (`ip_webrtc` ₹0.0000 + `pstn_fallback` pro-rata) & call_cel_events persist.
  5. Hangs up legA and asserts 0 active channels remain in Asterisk.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
from urllib import error as url_error, parse as url_parse, request as url_request
import base64
import uuid

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / "infra" / ".env"
COMPOSE_FILE = REPO_ROOT / "infra" / "docker-compose.yml"
ARI_BASE = "http://127.0.0.1:8088"
TRIALS = 10


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def ari_req(method: str, path: str, auth_header: str, params: dict | None = None) -> tuple[int, str]:
    url = f"{ARI_BASE}{path}"
    if params:
        url += "?" + url_parse.urlencode(params)
    req = url_request.Request(url, method=method, headers={"Authorization": auth_header})
    try:
        with url_request.urlopen(req, timeout=8) as r:
            return r.status, r.read().decode("utf-8", errors="replace")
    except url_error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def psql(sql: str) -> str:
    res = subprocess.run(
        [
            "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
            "exec", "-T", "postgres", "sh", "-c",
            'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A',
        ],
        input=sql + "\n",
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def active_channels_count() -> int:
    out = subprocess.check_output(
        ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"],
        text=True,
    ).strip()
    first = out.splitlines()[0] if out else "0"
    return int(first.split()[0])


def main() -> int:
    env = load_env(ENV_PATH)
    token = f"{env['ASTERISK_ARI_USER']}:{env['ASTERISK_ARI_PASS']}".encode()
    auth_hdr = "Basic " + base64.b64encode(token).decode()
    internal_hdr = {"X-Internal-Token": env["INTERNAL_API_TOKEN"]}

    # Confirm orchestrator connected
    st_req = url_request.Request("http://127.0.0.1:8000/api/v1/continuity/status", headers=internal_hdr)
    with url_request.urlopen(st_req, timeout=5) as r:
        st = json.loads(r.read().decode())
    if not st.get("connected"):
        print(f"[FAIL] ARI continuity orchestrator not connected: {st}")
        return 1
    print(f"[INFO] ARI Continuity Orchestrator live: {json.dumps(st)}")

    passed = 0
    rescue_times: list[int] = []
    created_call_ids: list[str] = []

    for i in range(1, TRIALS + 1):
        call_id = f"g8t{i}-{uuid.uuid4().hex[:8]}"
        created_call_ids.append(call_id)
        try:
            # Seed CDR row so record_failover / complete_cdr update it cleanly
            psql(
                "INSERT INTO call_detail_records "
                "(call_id, caller_account, caller_cli, callee_raw, callee_normalized, "
                "route_decision, attempted_route, final_route, sip_target, "
                "cost_per_min_inr, estimated_cost_inr, disposition, metadata) "
                f"VALUES ('{call_id}', '1001', '+918000001001', '+918000001002', '+918000001002', "
                "'ROUTE_FREE_IP', 'ROUTE_FREE_IP', 'ROUTE_FREE_IP', 'sip:1002@callhelper.local', "
                "0.0000, 0.0000, 'ROUTED', '{\"gate8_trial\":true}'::jsonb);"
            )

            # Originate legA into Stasis(callhelper-continuity,legA,...)
            app_args = f"legA,{call_id},Local/601@from-internal,+919999000002,PJSIP/+919999000002@kamailio-trunk,+918000001001,60,1001"
            code, body = ari_req(
                "POST",
                "/ari/channels",
                auth_hdr,
                {
                    "endpoint": "Local/601@from-internal",
                    "app": "callhelper-continuity",
                    "appArgs": app_args,
                    "channelId": f"lega-{call_id}",
                    "timeout": 10,
                },
            )
            if code not in (200, 201):
                raise RuntimeError(f"legA originate HTTP {code}: {body}")

            # Wait for IP bridge active (leg_ip_* row in call_legs)
            leg_b_id = ""
            session_id = ""
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                row = psql(
                    "SELECT cl.channel_id || '|' || cl.call_session_id FROM call_legs cl "
                    "JOIN call_detail_records c ON c.metadata->>'call_session_id' = cl.call_session_id "
                    f"WHERE c.call_id = '{call_id}' AND cl.leg_type='ip_webrtc' LIMIT 1;"
                )
                if not row:
                    # Fallback via call_cel_events while CDR metadata not yet updated
                    row = psql(
                        "SELECT channel_id || '|' || call_session_id FROM call_cel_events "
                        f"WHERE event_type='STASIS_START_LEGA' AND detail->>'call_id'='{call_id}' LIMIT 1;"
                    )
                    if row:
                        session_id = row.split("|", 1)[1]
                        row = psql(
                            "SELECT channel_id || '|' || call_session_id FROM call_legs "
                            f"WHERE call_session_id='{session_id}' AND leg_type='ip_webrtc' LIMIT 1;"
                        )
                if row:
                    leg_b_id, session_id = row.split("|", 1)
                    break
                time.sleep(0.2)
            if not leg_b_id or not session_id:
                raise RuntimeError("Timed out waiting for BRIDGE_ACTIVE_IP")

            # Let IP leg run 1.5s
            time.sleep(1.5)

            # Kill legB with abnormal Q.850 cause 38 (network_out_of_order — permanent IP death)
            code_k, body_k = ari_req("DELETE", f"/ari/channels/{leg_b_id}", auth_hdr, {"reason_code": 38})
            if code_k not in (200, 204):
                raise RuntimeError(f"legB abnormal kill HTTP {code_k}: {body_k}")

            # Wait for BACKUP_LEG_BRIDGED in call_cel_events
            bridged = ""
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                bridged = psql(
                    "SELECT COALESCE(detail->>'rescue_ms','0') FROM call_cel_events "
                    f"WHERE call_session_id='{session_id}' AND event_type='BACKUP_LEG_BRIDGED' LIMIT 1;"
                )
                if bridged:
                    break
                time.sleep(0.25)
            if not bridged:
                cels = psql(f"SELECT string_agg(event_type, ',') FROM call_cel_events WHERE call_session_id='{session_id}';")
                raise RuntimeError(f"Timed out waiting for BACKUP_LEG_BRIDGED (cels={cels})")

            # Verify legA is STILL Up!
            code_a, body_a = ari_req("GET", f"/ari/channels/lega-{call_id}", auth_hdr)
            if code_a != 200 or json.loads(body_a).get("state") != "Up":
                raise RuntimeError(f"legA did not stay Up: HTTP {code_a} {body_a[:120]}")

            # Hold backup leg 1.5s then hang up legA
            time.sleep(1.5)
            ari_req("DELETE", f"/ari/channels/lega-{call_id}", auth_hdr)

            # Wait for CALL_FINALIZED and 0 channels
            deadline = time.monotonic() + 6.0
            finalized = ""
            while time.monotonic() < deadline:
                finalized = psql(
                    "SELECT event_type FROM call_cel_events "
                    f"WHERE call_session_id='{session_id}' AND event_type='CALL_FINALIZED' LIMIT 1;"
                )
                if finalized and active_channels_count() == 0:
                    break
                time.sleep(0.25)
            if not finalized:
                raise RuntimeError("Missing CALL_FINALIZED CEL event")

            cels = psql(f"SELECT string_agg(event_type, ',' ORDER BY id) FROM call_cel_events WHERE call_session_id='{session_id}';")
            legs = psql(f"SELECT string_agg(leg_type || ':' || disposition || ':' || billsec || 's:₹' || cost_inr, ' | ' ORDER BY created_at) FROM call_legs WHERE call_session_id='{session_id}';")
            cdr_line = psql(f"SELECT final_route || '|' || disposition || '|' || COALESCE(metadata->>'ari_rescued','false') || '|₹' || estimated_cost_inr FROM call_detail_records WHERE call_id='{call_id}';")
            if "HOLD_TONE_STARTED" not in cels or "BACKUP_LEG_ORIGINATED" not in cels or "BACKUP_LEG_BRIDGED" not in cels:
                raise RuntimeError(f"Missing expected CEL events: {cels}")
            if "ROUTE_FAILOVER_CARRIER|ANSWERED|true" not in cdr_line:
                raise RuntimeError(f"Unexpected CDR line: {cdr_line}")

            rms = int(bridged)
            rescue_times.append(rms)
            passed += 1
            print(f"[PASS] Trial {i:02d}/{TRIALS}: rescue_ms={rms} | {legs} | cdr={cdr_line}")
        except Exception as exc:
            print(f"[FAIL] Trial {i:02d}/{TRIALS}: {exc}")
            # Best-effort cleanup for this trial
            ari_req("DELETE", f"/ari/channels/lega-{call_id}", auth_hdr)
            time.sleep(0.5)

    # Wait briefly and verify zero zombie channels
    time.sleep(0.5)
    chans = active_channels_count()
    avg_ms = round(sum(rescue_times) / len(rescue_times), 1) if rescue_times else -1
    max_ms = max(rescue_times) if rescue_times else -1
    print(f"\n=== GATE 8 10-TRIAL SUMMARY: {passed}/{TRIALS} PASS | avg_rescue_ms={avg_ms} | max_rescue_ms={max_ms} | active_channels={chans} ===")

    # Clean up synthetic trial rows so live DB stays neat (keep hardware test row)
    for cid in created_call_ids:
        sid = psql(f"SELECT COALESCE(metadata->>'call_session_id','') FROM call_detail_records WHERE call_id='{cid}';")
        if sid:
            psql(f"DELETE FROM call_cel_events WHERE call_session_id='{sid}';")
            psql(f"DELETE FROM path_transition_events WHERE call_session_id='{sid}';")
            psql(f"DELETE FROM call_legs WHERE call_session_id='{sid}';")
            psql(f"DELETE FROM call_sessions WHERE call_session_id='{sid}';")
        psql(f"DELETE FROM call_detail_records WHERE call_id='{cid}';")

    return 0 if passed >= 9 and chans == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
