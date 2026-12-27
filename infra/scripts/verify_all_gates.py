#!/usr/bin/env python3
"""Call_Helper Master Regression Verifier (one-command gate runner).

Modes:
    --mode=fast  (default): Core Docker, pytest, economics, SIP, security, offline-lan selftest,
                            web lint/tsc, 2-browser WebRTC, Gate 9 Compliance UI, Gate 8 ARI
                            10-trial, WORM CDR export/verify, and live hygiene/log assertions.
    --mode=full:            Adds Gate 10 50-call load bench + Chaos & Postgres DR drill.

Never prints secrets or raw infra/.env values.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib import request as url_request

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_COMPOSE = REPO_ROOT / "infra" / "docker-compose.yml"
INFRA_ENV = REPO_ROOT / "infra" / ".env"


def _load_env_key(key: str) -> str:
    if not INFRA_ENV.is_file():
        return ""
    for raw in INFRA_ENV.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            return v.strip()
    return ""


@dataclass
class CheckResult:
    name: str
    passed: bool
    duration_s: float
    summary: str


def _run_shell(cmd: list[str], *, cwd: Path = REPO_ROOT, timeout: int = 240, env: dict[str, str] | None = None) -> tuple[bool, float, str]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            text=True,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        dt = time.monotonic() - t0
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, dt, out
    except subprocess.TimeoutExpired:
        return False, time.monotonic() - t0, f"TIMEOUT after {timeout}s"


def _tail_line(output: str, fallback: str) -> str:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    return (lines[-1] if lines else fallback)[:90]


def check_stack_and_configs() -> CheckResult:
    t0 = time.monotonic()
    ok1, _, out1 = _run_shell(
        ["docker", "compose", "-f", str(INFRA_COMPOSE), "--env-file", str(INFRA_ENV), "ps", "--format", "{{.Name}}={{.Health}}"]
    )
    healthy = [ln for ln in out1.splitlines() if ln.endswith("=healthy")]
    if not ok1 or len(healthy) < 9:
        return CheckResult("1. Stack Health & Configs", False, time.monotonic() - t0, f"healthy={len(healthy)}/9")

    ok2, _, out2 = _run_shell(
        ["docker", "compose", "-f", str(INFRA_COMPOSE), "--env-file", str(INFRA_ENV), "exec", "-T", "kamailio", "kamailio", "-c", "-f", "/etc/kamailio/kamailio.cfg"]
    )
    if not ok2 or "config file ok" not in out2:
        return CheckResult("1. Stack Health & Configs", False, time.monotonic() - t0, "kamailio -c failed")

    ok3, _, _ = _run_shell(
        ["docker", "compose", "-f", str(REPO_ROOT / "infra/deploy-linux-ha/docker-compose.ha.yml"), "--env-file", str(INFRA_ENV), "config", "-q"]
    )
    if not ok3:
        return CheckResult("1. Stack Health & Configs", False, time.monotonic() - t0, "HA compose invalid")
    return CheckResult("1. Stack Health & Configs", True, time.monotonic() - t0, f"{len(healthy)}/9 healthy, kamailio -c OK, HA OK")


def check_control_api_pytest() -> CheckResult:
    t0 = time.monotonic()
    ok_b, _, out_b = _run_shell(["docker", "build", "--target", "test", "-t", "callhelper-control-api-test", "./control-api"])
    if not ok_b:
        return CheckResult("2. Control-API Pytest", False, time.monotonic() - t0, _tail_line(out_b, "build failed"))
    ok, _, out = _run_shell(
        ["docker", "run", "--rm", "--network", "infra_callnet", "--env-file", str(INFRA_ENV), "-e", "POSTGRES_HOST=postgres", "callhelper-control-api-test"]
    )
    summary = next((ln.strip() for ln in reversed(out.splitlines()) if "passed" in ln or "failed" in ln), _tail_line(out, "done"))
    return CheckResult("2. Control-API Pytest", ok, time.monotonic() - t0, summary[:90])


def check_economics_pytest() -> CheckResult:
    ok, dt, out = _run_shell(
        [
            "docker", "run", "--rm",
            "-v", f"{REPO_ROOT / 'docs/research'}:/econ:ro",
            "-w", "/econ",
            "callhelper-control-api-test",
            "pytest", "-q", "-o", "addopts=", "test_economics_model.py",
        ]
    )
    summary = next((ln.strip() for ln in reversed(out.splitlines()) if "passed" in ln or "failed" in ln), _tail_line(out, "done"))
    return CheckResult("3. Economics Model Pytest", ok, dt, summary[:90])


def check_worm_cli() -> CheckResult:
    ok, dt, out = _run_shell(
        [
            "docker", "compose", "-f", str(INFRA_COMPOSE), "--env-file", str(INFRA_ENV),
            "exec", "-T", "control-api", "sh", "-c",
            "python -m app.export_worm_cdrs --out /tmp/worm-master-verify --days 30 "
            "&& python -m app.export_worm_cdrs --verify /tmp/worm-master-verify "
            "&& rm -rf /tmp/worm-master-verify",
        ]
    )
    summary = next((ln.strip() for ln in out.splitlines() if ln.startswith("WORM_VERIFY_")), _tail_line(out, "done"))
    return CheckResult("15. WORM CDR Export & Verify", ok and "WORM_VERIFY_OK" in out, dt, summary[:90])


def check_hygiene_and_logs() -> CheckResult:
    t0 = time.monotonic()
    issues: list[str] = []

    ok_ch, _, out_ch = _run_shell(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"])
    if not ok_ch or not out_ch.startswith("0 active channels"):
        issues.append(f"ch={out_ch.splitlines()[0] if out_ch else 'err'}")

    ok_r, _, out_r = _run_shell(
        [
            "docker", "compose", "-f", str(INFRA_COMPOSE), "--env-file", str(INFRA_ENV),
            "exec", "-T", "postgres", "sh", "-c",
            'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c "SELECT COUNT(*) FROM call_detail_records WHERE disposition=\'ROUTED\';"',
        ]
    )
    if not ok_r or out_r.strip() != "0":
        issues.append(f"stuck_routed={out_r.strip()}")

    internal_tok = _load_env_key("INTERNAL_API_TOKEN")
    try:
        req = url_request.Request("http://127.0.0.1:8000/api/v1/trunk/status", headers={"X-Internal-Token": internal_tok})
        with url_request.urlopen(req, timeout=5) as resp:
            trunk_mode = json.loads(resp.read().decode("utf-8")).get("trunk_mode")
        if trunk_mode != "mock":
            issues.append(f"trunk_mode={trunk_mode}")
    except Exception as exc:
        issues.append(f"trunk_status_err={exc}")

    _, _, ast_logs = _run_shell(["docker", "logs", "callhelper-asterisk-core", "--since", "10m"])
    ast_errs = ast_logs.count("This function requires a PJSIP channel")
    if ast_errs > 0:
        issues.append(f"ast_pjsip_errs={ast_errs}")

    _, _, kam_logs = _run_shell(["docker", "logs", "callhelper-kamailio"])
    kam_errs = kam_logs.count("could not create Via header")
    if kam_errs > 0:
        issues.append(f"kam_via_errs={kam_errs}")

    ok_ls, _, out_ls = _run_shell(["git", "ls-files"])
    bad_ext = (".env", ".pem", ".key", ".apk", ".keystore", "google-services.json")
    leaked = [
        f for f in out_ls.splitlines()
        if f.endswith(bad_ext) or ".venv/" in f or "firebase-adminsdk" in f
    ]
    if not ok_ls or leaked:
        issues.append(f"secrets={leaked[:3]}")

    ok = len(issues) == 0
    summary = "0 ch, 0 stuck, mock, ast_err=0, kam_via=0, secrets clean" if ok else "; ".join(issues)
    return CheckResult("18. Hygiene, Logs & Secrets", ok, time.monotonic() - t0, summary[:90])


def _android_env() -> dict[str, str]:
    env = dict(os.environ)
    brew_jdk17 = Path("/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home")
    if brew_jdk17.is_dir():
        env["JAVA_HOME"] = str(brew_jdk17)
        env["PATH"] = f"{brew_jdk17 / 'bin'}:{env.get('PATH', '')}"
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper Master Regression Verifier")
    parser.add_argument("--mode", choices=("fast", "full"), default="fast")
    args = parser.parse_args()

    results: list[CheckResult] = []
    results.append(check_stack_and_configs())
    results.append(check_control_api_pytest())
    results.append(check_economics_pytest())

    simple_checks: list[tuple[str, list[str], Path, dict[str, str] | None]] = [
        ("4. Phase 1 SIP Loopback", ["python3", "infra/scripts/verify_phase1_sip.py"], REPO_ROOT, None),
        ("5. Phase 9 PSTN Trunk (mock)", ["python3", "infra/scripts/verify_pstn_trunk.py"], REPO_ROOT, None),
        ("6. Phase 17 Security Probes", ["python3", "infra/scripts/test_security_phase17.py"], REPO_ROOT, None),
        ("7. Offline LAN Python Selftest", [str(REPO_ROOT / "offline-lan/.venv/bin/python"), "offline-lan/lan_peer.py", "--selftest"], REPO_ROOT, None),
        ("8. Offline LAN 2-Browser Call", ["node", "offline-lan/test_lan_webrtc.mjs"], REPO_ROOT, None),
        ("9. Web-Dialer ESLint & TSC", ["sh", "-c", "npx eslint . && npx tsc --noEmit"], REPO_ROOT / "web-dialer", None),
        ("10. Web-Dialer npm audit", ["npm", "audit", "--omit=dev", "--audit-level=high"], REPO_ROOT / "web-dialer", None),
        ("11. Android Lint & Debug APK", ["./gradlew", "lintDebug", "assembleDebug", "--quiet"], REPO_ROOT / "mobile-app/android", _android_env()),
        ("12. WebRTC 2-Browser Call (7/7)", ["node", "web-dialer/scripts/webrtc-call-test.mjs"], REPO_ROOT, None),
        ("13. Gate 9 Compliance UI", ["node", "web-dialer/scripts/test-gate9-compliance-ui.mjs"], REPO_ROOT, None),
        ("14. Gate 8 ARI 10-Trial", ["python3", "infra/scripts/test_gate8_ari_rescue_trials.py"], REPO_ROOT, None),
    ]
    for name, cmd, cwd, env in simple_checks:
        if name.startswith("12."):
            _run_shell(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1001"])
            _run_shell(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1002"])
            time.sleep(4.0)
        ok, dt, out = _run_shell(cmd, cwd=cwd, env=env)
        results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))

    results.append(check_worm_cli())

    if args.mode == "full":
        for name, cmd in [
            ("16. Gate 10 50-Call Load Bench", ["python3", "infra/scripts/test_gate10_load_50_concurrent.py"]),
            ("17. Gate 10 Chaos & DR Drill", ["python3", "infra/scripts/test_gate10_chaos_and_backup_drill.py"]),
        ]:
            ok, dt, out = _run_shell(cmd, cwd=REPO_ROOT, timeout=300)
            results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))

    results.append(check_hygiene_and_logs())

    print("\n| Check | Status | Time | Summary |")
    print("|---|---|---|---|")
    passed = 0
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        if r.passed:
            passed += 1
        safe_summary = r.summary.replace("|", "/")
        print(f"| {r.name} | {status} | {r.duration_s:.1f}s | {safe_summary} |")

    print(f"\nMASTER_VERIFY={passed}/{len(results)} ({'PASS' if passed == len(results) else 'FAIL'})")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
