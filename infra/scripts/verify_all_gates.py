#!/usr/bin/env python3
"""Call_Helper Master Regression Verifier (one-command gate runner).

Modes:
    --mode=fast  (default): Core Docker, pytest, economics, SIP, security, offline-lan selftest,
                            web lint/tsc, Android JVM tests/lint/APK, 2-browser WebRTC, Gate 9
                            Compliance UI, Gate 8 ARI 10-trial, WORM CDR export/verify, internal
                            metrics endpoint, and full-lifetime log/hygiene assertions.
    --mode=full:            Adds Gate 10 50-call load bench + Chaos & Postgres DR drill.
    --with-android:         Also installs the freshly built debug APK on the connected SIM-less
                            Android device (zero adb reverse) and runs live hardware checks.
    --with-android-cdp:     Also runs Chrome-CDP hardware tests for Phases 6, 7, and 8
                            (sets up adb reverse/forward temporarily and ALWAYS removes them).

Never prints secrets or raw infra/.env values.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib import error as url_error, request as url_request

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
    for ln in reversed(lines):
        if ln not in ("}", "{", "]", "[", ");"):
            return ln[:90]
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


def check_control_api_pip_audit() -> CheckResult:
    ok, dt, out = _run_shell(
        ["docker", "run", "--rm", "callhelper-control-api-test", "pip-audit", "-r", "requirements.txt"],
        timeout=120,
    )
    summary = next(
        (ln.strip() for ln in reversed(out.splitlines()) if "No known vulnerabilities" in ln or "vulnerabilit" in ln.lower()),
        _tail_line(out, "ok" if ok else "failed"),
    )
    return CheckResult("2b. Control-API pip-audit", ok, dt, summary[:90])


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


def check_metrics_endpoint() -> CheckResult:
    t0 = time.monotonic()
    try:
        try:
            with url_request.urlopen("http://127.0.0.1:8000/api/v1/metrics", timeout=5) as resp:
                return CheckResult("15b. Internal Metrics Endpoint", False, time.monotonic() - t0, f"unauth expected 401, got {resp.status}")
        except url_error.HTTPError as exc:
            if exc.code != 401:
                return CheckResult("15b. Internal Metrics Endpoint", False, time.monotonic() - t0, f"unauth expected 401, got {exc.code}")

        internal_tok = _load_env_key("INTERNAL_API_TOKEN")
        req_json = url_request.Request(
            "http://127.0.0.1:8000/api/v1/metrics",
            headers={"X-Internal-Token": internal_tok},
        )
        with url_request.urlopen(req_json, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ari = data.get("ari") or {}
        if "ip_offload_ratio_pct" not in data or "connected" not in ari:
            return CheckResult("15b. Internal Metrics Endpoint", False, time.monotonic() - t0, "missing expected JSON metrics keys")

        req_prom = url_request.Request(
            "http://127.0.0.1:8000/api/v1/metrics?format=prometheus",
            headers={"X-Internal-Token": internal_tok},
        )
        with url_request.urlopen(req_prom, timeout=5) as resp:
            ctype = resp.headers.get("Content-Type", "")
            prom_text = resp.read().decode("utf-8")
        if not ctype.startswith("text/plain") or "callhelper_ari_connected " not in prom_text:
            return CheckResult("15b. Internal Metrics Endpoint", False, time.monotonic() - t0, "invalid prometheus response")

        summary = (
            f"401 unauth, JSON+Prom OK, offload={data.get('ip_offload_ratio_pct')}%, "
            f"orig_ip_24h={data.get('orig_public_ip_coverage_24h_pct')}%, ari={int(bool(ari.get('connected')))}"
        )
        return CheckResult("15b. Internal Metrics Endpoint", True, time.monotonic() - t0, summary[:90])
    except Exception as exc:
        return CheckResult("15b. Internal Metrics Endpoint", False, time.monotonic() - t0, f"err={exc}"[:90])


def _check_adb_device_and_install() -> tuple[bool, str]:
    ok_dev, _, out_dev = _run_shell(["adb", "devices"])
    if not ok_dev:
        return False, "adb devices failed"
    online = [
        ln.split()[0]
        for ln in out_dev.splitlines()[1:]
        if "\tdevice" in ln
    ]
    if not online:
        return False, "no online ADB device found"
    ok_rev, _, out_rev = _run_shell(["adb", "reverse", "--list"])
    if not ok_rev or out_rev.strip():
        return False, f"adb reverse not empty: {out_rev.strip()[:50]}"
    apk_path = REPO_ROOT / "mobile-app/android/app/build/outputs/apk/debug/app-debug.apk"
    if not apk_path.is_file():
        return False, "debug APK missing"
    ok_inst, _, out_inst = _run_shell(["adb", "install", "-r", str(apk_path)], timeout=120)
    if not ok_inst or "Success" not in out_inst:
        return False, _tail_line(out_inst, "adb install failed")
    return True, f"installed APK on {len(online)} device, adb reverse empty"


def _get_online_adb_serial() -> str | None:
    ok_dev, _, out_dev = _run_shell(["adb", "devices"])
    if not ok_dev:
        return None
    for ln in out_dev.splitlines()[1:]:
        if "\tdevice" in ln:
            return ln.split()[0].strip()
    return None


def _pick_free_cdp_port(candidates: tuple[int, ...] = (9223, 9224, 9225, 9333)) -> int:
    for port in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _setup_android_cdp() -> tuple[bool, str, int, str]:
    serial = _get_online_adb_serial()
    if not serial:
        return False, "", 0, "no online ADB device found"
    cdp_port = _pick_free_cdp_port()
    for port in ("3000", "8000", "8443", "8089"):
        ok_r, _, out_r = _run_shell(["adb", "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"])
        if not ok_r:
            return False, serial, 0, f"adb reverse {port} failed: {out_r[:40]}"
    ok_f, _, out_f = _run_shell(["adb", "-s", serial, "forward", f"tcp:{cdp_port}", "localabstract:chrome_devtools_remote"])
    if not ok_f:
        return False, serial, 0, f"adb forward {cdp_port} failed: {out_f[:40]}"
    _run_shell(["adb", "-s", serial, "shell", "am", "force-stop", "com.callhelper.wifiphone"])
    _run_shell(["adb", "-s", serial, "shell", "pm", "grant", "com.android.chrome", "android.permission.RECORD_AUDIO"])
    _run_shell(["adb", "-s", serial, "shell", "svc", "power", "stayon", "usb"])
    _run_shell(["adb", "-s", serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"])
    _run_shell(["adb", "-s", serial, "shell", "wm", "dismiss-keyguard"])
    _run_shell(
        [
            "adb", "-s", serial, "shell", "am", "start",
            "-n", "com.android.chrome/com.google.android.apps.chrome.Main",
            "-d", "https://localhost:3000",
        ]
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        try:
            with url_request.urlopen(f"http://127.0.0.1:{cdp_port}/json/version", timeout=2) as resp:
                if resp.status != 200:
                    time.sleep(0.5)
                    continue
            with url_request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=2) as resp_list:
                targets = json.loads(resp_list.read().decode("utf-8"))
                if any(t.get("type") == "page" for t in targets):
                    return True, serial, cdp_port, f"CDP ready on :{cdp_port}"
        except Exception:
            pass
        time.sleep(0.5)
    return False, serial, cdp_port, f"CDP :{cdp_port} timed out after 20s"


def _teardown_android_cdp(serial: str, cdp_port: int = 0) -> None:
    if not serial:
        return
    _run_shell(["adb", "-s", serial, "reverse", "--remove-all"])
    if cdp_port > 0:
        _run_shell(["adb", "-s", serial, "forward", "--remove", f"tcp:{cdp_port}"])
    else:
        _run_shell(["adb", "-s", serial, "forward", "--remove-all"])
    _run_shell(["adb", "-s", serial, "shell", "svc", "power", "stayon", "false"])


def _qualify_core_endpoints() -> None:
    _run_shell(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1001"])
    _run_shell(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1002"])
    time.sleep(4.0)


def check_hygiene_and_logs(check_adb_empty: bool = False) -> CheckResult:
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

    # Full-lifetime log assertions (never masked by --since window)
    _, _, ast_logs = _run_shell(["docker", "logs", "callhelper-asterisk-core"])
    ast_errs = ast_logs.count("This function requires a PJSIP channel")
    if ast_errs > 0:
        issues.append(f"ast_pjsip_errs={ast_errs}")
    ast_remote_warns = ast_logs.count("Unknown or unavailable item requested: 'pjsip,remote_addr'")
    if ast_remote_warns > 0:
        issues.append(f"ast_remote_addr_warns={ast_remote_warns}")
    if "The use of '_.' for an extension is strongly discouraged" in ast_logs:
        issues.append("ast_exten_wildcard_warn")
    if "Module 'res_adsi' has been loaded" in ast_logs:
        issues.append("ast_res_adsi_warn")
    if "CEL pgsql config file missing global section" in ast_logs:
        issues.append("ast_cel_pgsql_warn")

    _, _, kam_logs = _run_shell(["docker", "logs", "callhelper-kamailio"])
    kam_errs = kam_logs.count("could not create Via header")
    if kam_errs > 0:
        issues.append(f"kam_via_errs={kam_errs}")

    if check_adb_empty:
        ok_rev, _, out_rev = _run_shell(["adb", "reverse", "--list"])
        if not ok_rev or out_rev.strip():
            issues.append(f"adb_reverse={out_rev.strip()[:30]}")

    ok_ls, _, out_ls = _run_shell(["git", "ls-files"])
    bad_ext = (".env", ".pem", ".key", ".apk", ".keystore", "google-services.json")
    leaked = [
        f for f in out_ls.splitlines()
        if f.endswith(bad_ext) or ".venv/" in f or "firebase-adminsdk" in f
    ]
    if not ok_ls or leaked:
        issues.append(f"secrets={leaked[:3]}")

    ok = len(issues) == 0
    summary = "0 ch, 0 stuck, mock, ast_err=0, ast_warn=0, kam_via=0, secrets clean" if ok else "; ".join(issues)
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
    parser.add_argument("--with-android", action="store_true", help="Install debug APK and run live Android hardware checks")
    parser.add_argument("--with-android-cdp", action="store_true", help="Run live Chrome-CDP hardware checks (Phases 6, 7, 8)")
    args = parser.parse_args()

    results: list[CheckResult] = []
    results.append(check_stack_and_configs())
    results.append(check_control_api_pytest())
    results.append(check_control_api_pip_audit())
    results.append(check_economics_pytest())

    simple_checks: list[tuple[str, list[str], Path, dict[str, str] | None]] = [
        ("4. Phase 1 SIP Loopback", ["python3", "infra/scripts/verify_phase1_sip.py"], REPO_ROOT, None),
        ("5. Phase 9 PSTN Trunk (mock)", ["python3", "infra/scripts/verify_pstn_trunk.py"], REPO_ROOT, None),
        ("6. Phase 17 Security Probes", ["python3", "infra/scripts/test_security_phase17.py"], REPO_ROOT, None),
        ("7. Offline LAN Python Selftest", [str(REPO_ROOT / "offline-lan/.venv/bin/python"), "offline-lan/lan_peer.py", "--selftest"], REPO_ROOT, None),
        ("8. Offline LAN 2-Browser Call", ["node", "offline-lan/test_lan_webrtc.mjs"], REPO_ROOT, None),
        ("9. Web-Dialer ESLint, TSC & Tests", ["sh", "-c", "npx eslint . && npx tsc --noEmit && npm test"], REPO_ROOT / "web-dialer", None),
        ("10. Web-Dialer npm audit", ["npm", "audit", "--omit=dev", "--audit-level=high"], REPO_ROOT / "web-dialer", None),
        ("11. Android Unit Tests, Lint & APK", ["./gradlew", "testDebugUnitTest", "lintDebug", "assembleDebug", "--quiet"], REPO_ROOT / "mobile-app/android", _android_env()),
        ("12. WebRTC 2-Browser Call (7/7)", ["node", "web-dialer/scripts/webrtc-call-test.mjs"], REPO_ROOT, None),
        ("13. Gate 9 Compliance UI", ["node", "web-dialer/scripts/test-gate9-compliance-ui.mjs"], REPO_ROOT, None),
        ("14. Gate 8 ARI 10-Trial", ["python3", "infra/scripts/test_gate8_ari_rescue_trials.py"], REPO_ROOT, None),
    ]
    for name, cmd, cwd, env in simple_checks:
        if name.startswith("12."):
            _qualify_core_endpoints()
        ok, dt, out = _run_shell(cmd, cwd=cwd, env=env)
        results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))

    results.append(check_worm_cli())
    results.append(check_metrics_endpoint())

    if args.with_android:
        t0 = time.monotonic()
        ok_adb, msg_adb = _check_adb_device_and_install()
        results.append(CheckResult("A0. Android APK Install (zero rev)", ok_adb, time.monotonic() - t0, msg_adb[:90]))
        if ok_adb:
            android_checks = [
                ("A1. Gate 6 Offline LAN (HW)", ["node", "mobile-app/scripts/test-gate6-offline-lan.mjs"]),
                ("A2. Phase 10 Lock-Screen Ring (HW)", ["node", "mobile-app/scripts/test-android-apk-locked-ring.mjs"]),
                ("A3. Gate 5/7 Resilience & FSM (HW)", ["node", "mobile-app/scripts/test-gate5-android-resilience.mjs"]),
                ("A4. Gate 8 ARI Rescue (HW)", ["node", "web-dialer/scripts/test-gate8-ari-rescue.mjs"]),
            ]
            for name, cmd in android_checks:
                _qualify_core_endpoints()
                ok, dt, out = _run_shell(cmd, cwd=REPO_ROOT, timeout=240)
                results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))
        else:
            for name in (
                "A1. Gate 6 Offline LAN (HW)",
                "A2. Phase 10 Lock-Screen Ring (HW)",
                "A3. Gate 5/7 Resilience & FSM (HW)",
                "A4. Gate 8 ARI Rescue (HW)",
            ):
                results.append(CheckResult(name, False, 0.0, "skipped: A0 failed"))

    if args.with_android_cdp:
        cdp_serial = ""
        cdp_port = 0
        try:
            ok_cdp, cdp_serial, cdp_port, cdp_msg = _setup_android_cdp()
            if ok_cdp:
                cdp_env = dict(os.environ)
                cdp_env["ANDROID_CDP_URL"] = f"http://127.0.0.1:{cdp_port}"
                cdp_checks = [
                    ("C0. Phase 5B Real Android 4-Call (CDP HW)", ["node", "web-dialer/scripts/android-real-device-call-test.mjs"]),
                    ("C1. Phase 6 Auto-Failover (CDP HW)", ["node", "web-dialer/scripts/test-phase6-failover.mjs"]),
                    ("C2. Phase 7 1-Tap Guest Link (CDP HW)", ["node", "web-dialer/scripts/test-phase7-guest-link.mjs"]),
                    ("C3. Phase 8 Forced TURN Relay (CDP HW)", ["node", "web-dialer/scripts/test-phase8-turn-relay.mjs"]),
                ]
                for name, cmd in cdp_checks:
                    _qualify_core_endpoints()
                    ok, dt, out = _run_shell(cmd, cwd=REPO_ROOT, timeout=240, env=cdp_env)
                    results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))
            else:
                for name in (
                    "C0. Phase 5B Real Android 4-Call (CDP HW)",
                    "C1. Phase 6 Auto-Failover (CDP HW)",
                    "C2. Phase 7 1-Tap Guest Link (CDP HW)",
                    "C3. Phase 8 Forced TURN Relay (CDP HW)",
                ):
                    results.append(CheckResult(name, False, 0.0, f"CDP setup failed: {cdp_msg}"[:90]))
        finally:
            _teardown_android_cdp(cdp_serial, cdp_port)

    if args.mode == "full":
        for name, cmd in [
            ("16. Gate 10 50-Call Load Bench", ["python3", "infra/scripts/test_gate10_load_50_concurrent.py"]),
            ("17. Gate 10 Chaos & DR Drill", ["python3", "infra/scripts/test_gate10_chaos_and_backup_drill.py"]),
        ]:
            ok, dt, out = _run_shell(cmd, cwd=REPO_ROOT, timeout=300)
            results.append(CheckResult(name, ok, dt, _tail_line(out, "ok" if ok else "failed")))

    results.append(check_hygiene_and_logs(check_adb_empty=(args.with_android or args.with_android_cdp)))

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
