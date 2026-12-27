#!/usr/bin/env python3
"""Gate 10 — Chaos, Auto-Recovery & PostgreSQL Backup/Restore Drill.

Covers DOC-08 Scenarios 14, 15 + Gate 10 DR backup/restore drill + POCO F4 5G memory snapshot:
  1. Scenario 14: Insert stale ROUTED CDR (>15 min old), restart `control-api`, verify
     startup reaper marks it FAILED (`reaped_stale_routed=true`) and ARI reconnects.
  2. Scenario 15: Restart `asterisk-core`, verify `control-api` automatically reconnects
     `callhelper-continuity` without manual restart, and `verify_phase1_sip.py` passes.
  3. Backup/Restore Drill: `pg_dump` live DB -> restore into `callhelper_restore_drill` ->
     compare exact row counts across all 9 core tables -> drop drill DB & temp dump.
  4. Device Footprint Snapshot: `adb shell dumpsys meminfo com.callhelper.wifiphone` (if connected).
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
from urllib import request as url_request
import uuid

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / "infra" / ".env"
COMPOSE_FILE = REPO_ROOT / "infra" / "docker-compose.yml"
DRILL_DB = "callhelper_restore_drill"
BACKUP_PATH = "/tmp/callhelper_g10_backup.sql"

TABLES = [
    "subscribers",
    "virtual_numbers",
    "private_enum_records",
    "call_detail_records",
    "call_sessions",
    "call_legs",
    "call_cel_events",
    "path_transition_events",
    "alembic_version",
]


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def psql(sql: str, db: str | None = None) -> str:
    db_expr = db if db else '"$POSTGRES_DB"'
    res = subprocess.run(
        [
            "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
            "exec", "-T", "postgres", "sh", "-c",
            f'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d {db_expr} -t -A',
        ],
        input=sql + "\n",
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def wait_url_ok(url: str, headers: dict[str, str] | None = None, timeout: float = 30.0) -> tuple[bool, float, str]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            req = url_request.Request(url, headers=headers or {})
            with url_request.urlopen(req, timeout=3) as r:
                if r.status == 200:
                    return True, round((time.monotonic() - t0) * 1000.0, 1), r.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        time.sleep(0.5)
    return False, round((time.monotonic() - t0) * 1000.0, 1), ""


def main() -> int:
    env = load_env(ENV_PATH)
    internal_hdr = {"X-Internal-Token": env["INTERNAL_API_TOKEN"]}
    report: dict[str, object] = {}

    # ---------------- Scenario 14: control-api restart + stale-ROUTED reaper ----------------
    print("=== SCENARIO 14: control-api restart + stale-ROUTED reaper ===")
    stale_cid = f"g10-stale-{uuid.uuid4().hex[:8]}"
    try:
        psql(
            "INSERT INTO call_detail_records "
            "(call_id, caller_account, caller_cli, callee_raw, callee_normalized, "
            "route_decision, attempted_route, final_route, sip_target, "
            "cost_per_min_inr, estimated_cost_inr, disposition, started_at, metadata) "
            f"VALUES ('{stale_cid}', '1001', '+918000001001', '1002', '1002', "
            "'ROUTE_FREE_IP', 'ROUTE_FREE_IP', 'ROUTE_FREE_IP', 'sip:1002@callhelper.local', "
            "0.0000, 0.0000, 'ROUTED', NOW() - INTERVAL '15 minutes', '{\"g10_chaos\":true}'::jsonb);"
        )
        t0 = time.monotonic()
        subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH), "restart", "control-api"],
            check=True,
        )
        ok_h, h_ms, _ = wait_url_ok("http://127.0.0.1:8000/health", timeout=30.0)
        if not ok_h:
            raise RuntimeError("control-api did not return /health 200 after restart")
        reap_row = psql(
            f"SELECT disposition || '|' || COALESCE(metadata->>'reaped_stale_routed','false') FROM call_detail_records WHERE call_id='{stale_cid}';"
        )
        ari_ok = False
        ari_ms = -1.0
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            _, _, body = wait_url_ok("http://127.0.0.1:8000/api/v1/continuity/status", headers=internal_hdr, timeout=2.0)
            if body and json.loads(body).get("connected"):
                ari_ok = True
                ari_ms = round((time.monotonic() - t0) * 1000.0, 1)
                break
            time.sleep(0.5)
        if reap_row != "FAILED|true" or not ari_ok:
            raise RuntimeError(f"Scenario 14 failed: reap_row={reap_row} ari_ok={ari_ok}")
        print(f"[PASS] Scenario 14: health_ms={h_ms} ari_reconnect_ms={ari_ms} reaped={reap_row}")
        report["scenario_14"] = {"status": "PASS", "health_ms": h_ms, "ari_reconnect_ms": ari_ms, "reaped": reap_row}
    finally:
        psql(f"DELETE FROM call_detail_records WHERE call_id='{stale_cid}';")

    # ---------------- Scenario 15: asterisk-core restart + auto ARI reconnect ----------------
    print("\n=== SCENARIO 15: asterisk-core restart + automatic ARI reconnect ===")
    t0 = time.monotonic()
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH), "restart", "asterisk-core"],
        check=True,
    )
    ast_ready = False
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        r = subprocess.run(
            ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show uptime"],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and "System uptime" in r.stdout:
            ast_ready = True
            break
        time.sleep(0.8)
    if not ast_ready:
        raise RuntimeError("asterisk-core failed to become ready after restart")
    ast_ms = round((time.monotonic() - t0) * 1000.0, 1)

    ari_reconnected = False
    ari_rec_ms = -1.0
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        _, _, body = wait_url_ok("http://127.0.0.1:8000/api/v1/continuity/status", headers=internal_hdr, timeout=2.0)
        apps = subprocess.run(
            ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "ari show apps"],
            capture_output=True,
            text=True,
        ).stdout
        if body and json.loads(body).get("connected") and "callhelper-continuity" in apps:
            ari_reconnected = True
            ari_rec_ms = round((time.monotonic() - t0) * 1000.0, 1)
            break
        time.sleep(0.5)
    if not ari_reconnected:
        raise RuntimeError("control-api did not auto-reconnect callhelper-continuity after asterisk-core restart")
    subprocess.run(["python3", str(REPO_ROOT / "infra/scripts/verify_phase1_sip.py")], check=True)
    subprocess.run(
        ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "database deltree registrar/contact"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"[PASS] Scenario 15: asterisk_ready_ms={ast_ms} ari_auto_reconnect_ms={ari_rec_ms} sip_reverify=PASS")
    report["scenario_15"] = {"status": "PASS", "asterisk_ready_ms": ast_ms, "ari_auto_reconnect_ms": ari_rec_ms}

    # ---------------- PostgreSQL Backup & Restore Drill ----------------
    print("\n=== DR DRILL: PostgreSQL pg_dump -> restore -> exact row-count match ===")
    try:
        t0 = time.monotonic()
        subprocess.run(
            [
                "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
                "exec", "-T", "postgres", "sh", "-c",
                f'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl -f {BACKUP_PATH}',
            ],
            check=True,
        )
        dump_bytes = int(
            subprocess.check_output(
                [
                    "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
                    "exec", "-T", "postgres", "sh", "-c", f"stat -c%s {BACKUP_PATH}",
                ],
                text=True,
            ).strip()
        )
        psql(f"DROP DATABASE IF EXISTS {DRILL_DB};", db="postgres")
        psql(f"CREATE DATABASE {DRILL_DB};", db="postgres")
        subprocess.run(
            [
                "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
                "exec", "-T", "postgres", "sh", "-c",
                f'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d {DRILL_DB} -f {BACKUP_PATH}',
            ],
            check=True,
        )
        drill_ms = round((time.monotonic() - t0) * 1000.0, 1)
        counts: dict[str, dict[str, int]] = {}
        mismatches = []
        for tbl in TABLES:
            src = int(psql(f"SELECT COUNT(*) FROM {tbl};"))
            dst = int(psql(f"SELECT COUNT(*) FROM {tbl};", db=DRILL_DB))
            counts[tbl] = {"source": src, "restored": dst}
            if src != dst:
                mismatches.append(f"{tbl}:{src}!={dst}")
        if mismatches:
            raise RuntimeError(f"Backup restore row-count mismatches: {mismatches}")
        print(f"[PASS] DR Drill: dump_bytes={dump_bytes} restore_ms={drill_ms} tables_matched={len(TABLES)}/{len(TABLES)}")
        print("  counts:", json.dumps(counts))
        report["dr_drill"] = {"status": "PASS", "dump_bytes": dump_bytes, "restore_ms": drill_ms, "counts": counts}
    finally:
        subprocess.run(
            [
                "docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(ENV_PATH),
                "exec", "-T", "postgres", "sh", "-c",
                f'psql -q -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS {DRILL_DB};" && rm -f {BACKUP_PATH}',
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # ---------------- POCO F4 5G Memory Footprint Snapshot (optional) ----------------
    print("\n=== ANDROID FOOTPRINT SNAPSHOT ===")
    devs = subprocess.run(["adb", "devices"], capture_output=True, text=True).stdout.splitlines()[1:]
    serial = next((l.split("\t")[0].strip() for l in devs if l.strip().endswith("\tdevice")), "")
    if serial:
        mem_out = subprocess.run(
            ["adb", "-s", serial, "shell", "dumpsys", "meminfo", "com.callhelper.wifiphone"],
            capture_output=True,
            text=True,
        ).stdout
        total_pss_line = next((l.strip() for l in mem_out.splitlines() if "TOTAL PSS:" in l or "TOTAL:" in l), "app_not_running")
        print(f"[INFO] serial={serial} {total_pss_line}")
        report["android_mem"] = total_pss_line
    else:
        print("[SKIP] No authorized ADB device attached")

    print("CHAOS_DR_SUMMARY=" + json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
