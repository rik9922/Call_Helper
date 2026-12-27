#!/usr/bin/env python3
"""Gate 10 — 50-Concurrent-Call Load & Control-API Burst Benchmark.

Measures real ARM64 container capacity with:
  1. 50 simultaneous Asterisk calls (100 active Local/ channels) held for 10 seconds
     between `601@from-internal` (440 Hz tone) and `600@from-internal` (Echo), zero
     external RTP ports consumed (transparently documented in report).
  2. 50 concurrent `/api/v1/route/resolve?target=+918000001002&caller=1001&log_cdr=false`
     requests against `control-api` (`X-Internal-Token`), reporting p50/p95/max ms.
  3. Live `docker stats --no-stream` CPU% & memory snapshot during peak load.
  4. Guaranteed teardown verifying 0 active channels remain.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import statistics
import subprocess
import time
from urllib import error as url_error, parse as url_parse, request as url_request
import uuid

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / "infra" / ".env"
ARI_BASE = "http://127.0.0.1:8088"
API_BASE = "http://127.0.0.1:8000"
TARGET_CALLS = 50
HOLD_SECONDS = 10


def load_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def ari_originate(auth_hdr: str, cid: str) -> tuple[bool, int, str]:
    params = url_parse.urlencode(
        {
            "endpoint": "Local/601@from-internal",
            "context": "from-internal",
            "extension": "600",
            "priority": 1,
            "channelId": cid,
            "timeout": 15,
        }
    )
    req = url_request.Request(f"{ARI_BASE}/ari/channels?{params}", method="POST", headers={"Authorization": auth_hdr})
    try:
        with url_request.urlopen(req, timeout=10) as r:
            return r.status in (200, 201), r.status, ""
    except url_error.HTTPError as e:
        return False, e.code, e.read().decode("utf-8", errors="replace")[:120]
    except Exception as e:
        return False, 0, str(e)[:120]


def ari_hangup(auth_hdr: str, cid: str) -> None:
    req = url_request.Request(f"{ARI_BASE}/ari/channels/{cid}", method="DELETE", headers={"Authorization": auth_hdr})
    try:
        with url_request.urlopen(req, timeout=5):
            pass
    except Exception:
        pass


def api_resolve(internal_token: str) -> tuple[bool, float, int]:
    t0 = time.perf_counter()
    req = url_request.Request(
        f"{API_BASE}/api/v1/route/resolve?target=%2B918000001002&caller=1001&log_cdr=false",
        headers={"X-Internal-Token": internal_token},
    )
    try:
        with url_request.urlopen(req, timeout=10) as r:
            _ = r.read()
            return r.status == 200, (time.perf_counter() - t0) * 1000.0, r.status
    except url_error.HTTPError as e:
        return False, (time.perf_counter() - t0) * 1000.0, e.code
    except Exception:
        return False, (time.perf_counter() - t0) * 1000.0, 0


def ast_channel_summary() -> tuple[int, int]:
    out = subprocess.check_output(
        ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"],
        text=True,
    )
    chans = calls = 0
    for line in out.splitlines():
        parts = line.strip().split()
        if "active channel" in line and parts:
            chans = int(parts[0])
        elif "active call" in line and parts:
            calls = int(parts[0])
    return chans, calls


def docker_stats_snapshot() -> list[dict[str, str]]:
    out = subprocess.check_output(
        [
            "docker",
            "stats",
            "--no-stream",
            "--format",
            "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}",
            "callhelper-asterisk-core",
            "callhelper-control-api",
            "callhelper-kamailio",
            "callhelper-postgres",
            "callhelper-redis",
            "callhelper-coturn",
            "callhelper-edge",
        ],
        text=True,
    )
    rows = []
    for line in out.strip().splitlines():
        parts = line.split("|")
        if len(parts) == 4:
            rows.append({"name": parts[0], "cpu": parts[1], "mem": parts[2], "mem_pct": parts[3]})
    return rows


def main() -> int:
    env = load_env(ENV_PATH)
    auth_hdr = "Basic " + base64.b64encode(
        f"{env['ASTERISK_ARI_USER']}:{env['ASTERISK_ARI_PASS']}".encode()
    ).decode()
    internal_token = env["INTERNAL_API_TOKEN"]

    channel_ids = [f"g10load-{i:02d}-{uuid.uuid4().hex[:6]}" for i in range(TARGET_CALLS)]
    print(f"=== GATE 10 LOAD BENCHMARK: {TARGET_CALLS} CONCURRENT CALLS + {TARGET_CALLS} CONCURRENT API RESOLVES ===")

    t_setup = time.perf_counter()
    orig_ok = 0
    orig_errs: list[str] = []
    try:
        with ThreadPoolExecutor(max_workers=20) as ex:
            futs = [ex.submit(ari_originate, auth_hdr, cid) for cid in channel_ids]
            for f in as_completed(futs):
                ok, code, err = f.result()
                if ok:
                    orig_ok += 1
                else:
                    orig_errs.append(f"HTTP {code}: {err}")
        setup_ms = round((time.perf_counter() - t_setup) * 1000.0, 1)
        time.sleep(2.0)
        peak_chans, peak_calls = ast_channel_summary()
        print(f"[INFO] Originate: {orig_ok}/{TARGET_CALLS} ok in {setup_ms} ms | peak_channels={peak_chans} peak_calls={peak_calls}")

        # 50 concurrent /api/v1/route/resolve requests while 50 calls are active
        api_ok = 0
        api_lats: list[float] = []
        with ThreadPoolExecutor(max_workers=TARGET_CALLS) as ex:
            futs = [ex.submit(api_resolve, internal_token) for _ in range(TARGET_CALLS)]
            for f in as_completed(futs):
                ok, lat_ms, _code = f.result()
                api_lats.append(lat_ms)
                if ok:
                    api_ok += 1
        api_lats.sort()
        p50 = round(statistics.median(api_lats), 1)
        p95 = round(api_lats[min(len(api_lats) - 1, int(len(api_lats) * 0.95))], 1)
        pmax = round(max(api_lats), 1)
        print(f"[INFO] Concurrent API burst: {api_ok}/{TARGET_CALLS} HTTP 200 | p50={p50}ms p95={p95}ms max={pmax}ms")

        # Hold active calls and snapshot resource usage
        stats_rows = docker_stats_snapshot()
        print("[STATS] Peak-load container usage:")
        for r in stats_rows:
            print(f"  {r['name']:26s} CPU={r['cpu']:>8s}  MEM={r['mem']} ({r['mem_pct']})")
        time.sleep(HOLD_SECONDS - 2.0)
        sustained_chans, sustained_calls = ast_channel_summary()
        print(f"[INFO] Sustained after {HOLD_SECONDS}s: channels={sustained_chans} calls={sustained_calls}")
    finally:
        with ThreadPoolExecutor(max_workers=20) as ex:
            list(ex.map(lambda cid: ari_hangup(auth_hdr, cid), channel_ids))
        subprocess.run(
            ["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "channel request hangup all"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    # Verify complete teardown
    end_chans = end_calls = 0
    for _ in range(10):
        time.sleep(0.5)
        end_chans, end_calls = ast_channel_summary()
        if end_chans == 0 and end_calls == 0:
            break

    passed = (
        orig_ok == TARGET_CALLS
        and peak_calls >= TARGET_CALLS
        and api_ok == TARGET_CALLS
        and end_chans == 0
    )
    summary = {
        "target_calls": TARGET_CALLS,
        "originate_ok": orig_ok,
        "setup_ms": setup_ms,
        "peak_channels": peak_chans,
        "peak_calls": peak_calls,
        "sustained_calls": sustained_calls,
        "api_ok": api_ok,
        "api_p50_ms": p50,
        "api_p95_ms": p95,
        "api_max_ms": pmax,
        "post_teardown_channels": end_chans,
        "stats": stats_rows,
        "errors": orig_errs[:5],
        "verdict": "PASS" if passed else "FAIL",
    }
    print("LOAD_SUMMARY=" + json.dumps(summary))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
