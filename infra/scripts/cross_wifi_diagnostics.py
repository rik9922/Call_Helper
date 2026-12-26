#!/usr/bin/env python3
"""
Call_Helper Phase 8 — Unplugged Cross-Wi-Fi Field Test Diagnostics Kit.

Monitors:
  1. Tailscale WireGuard IPv4 & peer connectivity (no adb reverse needed).
  2. Active Asterisk PJSIP registrations & RTT (`pjsip show contacts`).
  3. Coturn TURN relay allocations & traffic from container logs.
  4. Control API health & recent CDR route decisions.
  5. Optional JSON report export (`--out docs/research/cross-wifi-report.json`).

Usage:
  python3 infra/scripts/cross_wifi_diagnostics.py
  python3 infra/scripts/cross_wifi_diagnostics.py --watch 5 --samples 6
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
from urllib import request as url_request


def run_cmd(cmd: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def check_tailscale() -> dict[str, Any]:
    rc, ip_out = run_cmd(["tailscale", "ip", "-4"])
    ts_ip = ip_out.splitlines()[0].strip() if rc == 0 and ip_out else None
    rc_st, st_out = run_cmd(["tailscale", "status", "--json"])
    peers: list[dict[str, Any]] = []
    backend_state = "unknown"
    if rc_st == 0 and st_out:
        try:
            data = json.loads(st_out)
            backend_state = str(data.get("BackendState", "unknown"))
            for p in (data.get("Peer") or {}).values():
                peers.append(
                    {
                        "host": p.get("HostName"),
                        "os": p.get("OS"),
                        "ips": p.get("TailscaleIPs", []),
                        "online": bool(p.get("Online")),
                        "relay": p.get("Relay"),
                        "cur_addr": p.get("CurAddr"),
                    }
                )
        except json.JSONDecodeError:
            pass
    return {
        "installed": rc == 0 or "not found" not in ip_out.lower(),
        "backend_state": backend_state,
        "ipv4": ts_ip,
        "peers": peers,
    }


def check_sip_contacts() -> list[dict[str, Any]]:
    rc, out = run_cmd(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show contacts"])
    if rc != 0:
        return []
    contacts: list[dict[str, Any]] = []
    pattern = re.compile(r"^\s*Contact:\s+(\S+?)/(\S+)\s+\S+\s+(\S+)\s+(\S+)", re.MULTILINE)
    for m in pattern.finditer(out):
        aor, uri, status, rtt = m.groups()
        if aor.startswith("<"):
            continue
        try:
            rtt_val: float | None = None if rtt == "nan" else float(rtt)
        except ValueError:
            rtt_val = None
        contacts.append({"aor": aor, "uri": uri, "status": status, "rtt_ms": rtt_val})
    return contacts


def check_coturn_allocations() -> dict[str, Any]:
    rc, out = run_cmd(["docker", "logs", "--since", "120s", "callhelper-coturn"], timeout=10)
    if rc != 0:
        return {"allocations": 0, "relay_events": 0, "bytes_mentioned": False}
    allocs = len(re.findall(r"ALLOCATE.*success|realm=.*session .*allocate|usage: realm=", out, re.IGNORECASE))
    relays = len(re.findall(r"session .*usage:.*rp=|relay.*49\d{3}|create permission|channel bind", out, re.IGNORECASE))
    return {"allocations": allocs, "relay_events": relays, "log_lines_scanned": len(out.splitlines())}


def check_api_health(api_url: str) -> dict[str, Any]:
    try:
        with url_request.urlopen(f"{api_url}/health", timeout=2) as resp:
            return {"ok": resp.status == 200, "status": resp.status}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def check_active_rtp_stats() -> list[dict[str, Any]]:
    rc, out = run_cmd(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show channelstats"])
    if rc != 0:
        return []
    stats: list[dict[str, Any]] = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("BridgeId") or s.startswith("===") or s.startswith("Objects") or s.startswith("No objects"):
            continue
        stats.append({"raw": s})
    return stats


def check_recent_cdrs(repo_root: Path) -> list[dict[str, Any]]:
    env_file = repo_root / "infra/.env"
    pg_user, pg_db = "callhelper", "callhelper"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("POSTGRES_USER="):
                pg_user = line.split("=", 1)[1].strip()
            elif line.startswith("POSTGRES_DB="):
                pg_db = line.split("=", 1)[1].strip()
    sql = (
        "SELECT COALESCE(json_agg(t), '[]'::json) FROM ("
        "SELECT id, caller_account, callee_normalized, "
        "COALESCE(final_route, route_decision) AS route, "
        "disposition, billsec, estimated_cost_inr::float AS cost "
        "FROM call_detail_records ORDER BY id DESC LIMIT 5"
        ") t;"
    )
    rc, out = run_cmd(
        ["docker", "exec", "callhelper-postgres", "psql", "-U", pg_user, "-d", pg_db, "-t", "-A", "-c", sql],
        timeout=6,
    )
    if rc != 0 or not out:
        return []
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return []


def collect_snapshot(api_url: str) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    _, mac_wifi = run_cmd(["ipconfig", "getifaddr", "en0"])
    ts = check_tailscale()
    contacts = check_sip_contacts()
    rtp_stats = check_active_rtp_stats()
    coturn = check_coturn_allocations()
    health = check_api_health(api_url)
    cdrs = check_recent_cdrs(repo_root)
    avail_users = [c for c in contacts if c["status"] == "Avail"]
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "mac_wifi_ip": mac_wifi.strip() or None,
        "tailscale": ts,
        "api_health": health,
        "sip_contacts": contacts,
        "avail_contacts_count": len(avail_users),
        "active_rtp_stats": rtp_stats,
        "coturn_last_120s": coturn,
        "recent_cdrs": [
            {
                "id": c.get("id"),
                "caller": c.get("caller_account"),
                "callee": c.get("callee_normalized"),
                "route": c.get("route"),
                "disposition": c.get("disposition"),
                "billsec": c.get("billsec"),
                "cost": c.get("cost"),
            }
            for c in cdrs
        ],
    }


def print_summary(snap: dict[str, Any]) -> None:
    ts = snap["tailscale"]
    print(f"\n=== Call_Helper Cross-Wi-Fi Diagnostics ({snap['timestamp']}) ===")
    print(f"Mac Wi-Fi IP:   {snap['mac_wifi_ip']}")
    print(f"Tailscale:      state={ts['backend_state']} ipv4={ts['ipv4'] or '<not logged in>'} peers={len(ts['peers'])}")
    for p in ts["peers"]:
        print(f"  - {p['host']} ({p['os']}): online={p['online']} ips={p['ips']} cur={p['cur_addr']} relay={p['relay']}")
    print(f"Control API:    {'PASS' if snap['api_health'].get('ok') else 'FAIL'}")
    print(f"SIP Contacts:   {snap['avail_contacts_count']}/{len(snap['sip_contacts'])} Avail")
    for c in snap["sip_contacts"]:
        print(f"  - {c['aor']:16s} {c['status']:8s} rtt={c['rtt_ms']} ms")
    if snap.get("active_rtp_stats"):
        print("Active RTP Channel Stats:")
        for row in snap["active_rtp_stats"]:
            print(f"  {row['raw']}")
    ct = snap["coturn_last_120s"]
    print(f"Coturn (120s):  allocations={ct['allocations']} relay_events={ct['relay_events']}")
    if snap["recent_cdrs"]:
        print("Recent CDRs:")
        for c in snap["recent_cdrs"]:
            print(f"  #{c['id']} {c['caller']} -> {c['callee']} | {c['route']} | {c['disposition']} | {c['billsec']}s | ₹{c.get('cost', 0):.4f}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper unplugged cross-Wi-Fi diagnostics kit")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--watch", type=float, default=0.0, help="Seconds between polls (0 = single snapshot)")
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument("--out", default="", help="Optional JSON output path")
    args = parser.parse_args()

    snapshots: list[dict[str, Any]] = []
    for i in range(max(1, args.samples)):
        snap = collect_snapshot(args.api_url)
        snapshots.append(snap)
        print_summary(snap)
        if args.watch > 0 and i + 1 < args.samples:
            time.sleep(args.watch)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(snapshots, indent=2) + "\n")
        print(f"\nWrote {len(snapshots)} snapshot(s) to {out_path}")

    return 0 if snapshots[-1]["api_health"].get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
