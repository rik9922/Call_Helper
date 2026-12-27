#!/usr/bin/env python3
"""
Call_Helper Phase 17 — Automated Infrastructure & Signaling Security Regression Test (stdlib only).

Verifies:
  1. C1: Unauthenticated UDP INVITE to +919999000001 via Kamailio (127.0.0.1:5060)
         returns 401/403 (never 200 OK), creates 0 CDRs, and leaves 0 active Asterisk channels.
  2. H3/M4: Ports 15060/udp (Asterisk), 5060/udp+tcp (Kamailio), and 8080/tcp (Kamailio WS)
            are bound strictly to 127.0.0.1 (never 0.0.0.0 / ::).
  3. H3/M4: Direct UDP OPTIONS probes to Mac LAN IP on 15060 and 5060 receive no SIP reply.
"""

from __future__ import annotations

from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid


REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / "infra" / ".env"


def run_cmd(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return (proc.stdout + proc.stderr).strip()


def run_psql(sql: str) -> str:
    return run_cmd(
        [
            "docker",
            "compose",
            "-f",
            str(REPO_ROOT / "infra/docker-compose.yml"),
            "--env-file",
            str(ENV_PATH),
            "exec",
            "-T",
            "postgres",
            "sh",
            "-c",
            f'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c "{sql}"',
        ]
    )


def get_lan_ip() -> str:
    return run_cmd(["ipconfig", "getifaddr", "en0"])


def test_c1_unauth_invite_rejected() -> bool:
    print("=== 1. C1: Unauthenticated INVITE via Kamailio 127.0.0.1:5060 ===")
    before_id = int(run_psql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records;") or "0")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(1.5)
    port = sock.getsockname()[1]
    cid = f"sec17-{uuid.uuid4().hex[:8]}"
    branch = f"z9hG4bK{uuid.uuid4().hex[:8]}"
    tag = uuid.uuid4().hex[:6]
    sdp = (
        "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
        "m=audio 40000 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\n"
    )
    invite = (
        f"INVITE sip:+919999000001@callhelper.local SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP 127.0.0.1:{port};branch={branch};rport\r\n"
        f"From: <sip:nobody@callhelper.local>;tag={tag}\r\n"
        f"To: <sip:+919999000001@callhelper.local>\r\n"
        f"Call-ID: {cid}\r\n"
        f"CSeq: 1 INVITE\r\n"
        f"Contact: <sip:nobody@127.0.0.1:{port}>\r\n"
        f"Max-Forwards: 70\r\n"
        f"Content-Type: application/sdp\r\n"
        f"Content-Length: {len(sdp)}\r\n\r\n{sdp}"
    )
    responses: list[str] = []
    try:
        sock.sendto(invite.encode("utf-8"), ("127.0.0.1", 5060))
        deadline = time.time() + 4.0
        while time.time() < deadline:
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                break
            line = data.decode("utf-8", errors="ignore").split("\r\n", 1)[0]
            responses.append(line)
            if line.startswith(("SIP/2.0 2", "SIP/2.0 4", "SIP/2.0 5")):
                break
    finally:
        sock.close()

    time.sleep(0.5)
    after_cdrs = run_psql(f"SELECT id FROM call_detail_records WHERE id > {before_id};")
    chans = run_cmd(["docker", "exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"])
    rejected = any(" 401 " in r or " 403 " in r for r in responses) and not any("200 OK" in r for r in responses)
    no_cdr = after_cdrs == ""
    no_chans = chans.startswith("0 active channels")
    ok = rejected and no_cdr and no_chans
    print(f"[{'PASS' if ok else 'FAIL'}] responses={responses} new_cdrs={after_cdrs!r} channels={chans.splitlines()[0] if chans else ''}")
    return ok


def test_loopback_port_bindings() -> bool:
    print("\n=== 2. H3/M4/DEF-17: Loopback-Only Bindings (15060, 8089, 5060, 8080) ===")
    checks = [
        ("callhelper-asterisk-core", "5060/udp", "127.0.0.1:15060"),
        ("callhelper-asterisk-core", "8089/tcp", "127.0.0.1:8089"),
        ("callhelper-kamailio", "5060/udp", "127.0.0.1:5060"),
        ("callhelper-kamailio", "5060/tcp", "127.0.0.1:5060"),
        ("callhelper-kamailio", "8080/tcp", "127.0.0.1:8080"),
    ]
    all_ok = True
    for container, internal, expected in checks:
        out = run_cmd(["docker", "port", container, internal])
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        ok = lines == [expected]
        if not ok:
            all_ok = False
        print(f"[{'PASS' if ok else 'FAIL'}] {container} {internal} -> {lines} (expected [{expected!r}])")
    return all_ok


def test_lan_plaintext_ports_closed() -> bool:
    print("\n=== 3. H3/M4: LAN UDP OPTIONS Probes Refused / Silent (15060, 5060) ===")
    lan_ip = get_lan_ip()
    if not lan_ip:
        print("[SKIP] Could not detect en0 LAN IP")
        return True
    all_ok = True
    for target_port in (15060, 5060):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        msg = (
            f"OPTIONS sip:{lan_ip}:{target_port} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {lan_ip}:50999;branch=z9hG4bK{uuid.uuid4().hex[:8]}\r\n"
            f"From: <sip:probe@local>;tag=t1\r\n"
            f"To: <sip:{lan_ip}:{target_port}>\r\n"
            f"Call-ID: lan-probe-{uuid.uuid4().hex[:8]}\r\n"
            "CSeq: 1 OPTIONS\r\nMax-Forwards: 70\r\nContent-Length: 0\r\n\r\n"
        )
        got_reply = False
        try:
            sock.sendto(msg.encode("utf-8"), (lan_ip, target_port))
            data, _ = sock.recvfrom(2048)
            got_reply = bool(data)
        except (socket.timeout, ConnectionRefusedError, OSError):
            got_reply = False
        finally:
            sock.close()
        ok = not got_reply
        if not ok:
            all_ok = False
        print(f"[{'PASS' if ok else 'FAIL'}] {lan_ip}:{target_port}/udp reply_received={got_reply}")
    return all_ok


def main() -> int:
    results = [
        test_c1_unauth_invite_rejected(),
        test_loopback_port_bindings(),
        test_lan_plaintext_ports_closed(),
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
