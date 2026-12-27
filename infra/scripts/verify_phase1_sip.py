#!/usr/bin/env python3
"""
Call_Helper Phase 1 — Automated SIP Registration & Loopback Routing Test.
Uses Python stdlib only; reads credentials from infra/.env (never hardcoded).

Tests:
  1. REGISTER 1001 (WebRTC endpoint), 1001-sip, and 1002-sip via Kamailio (5060/udp)
  2. Internal IP call: 1001-sip -> 1002 (answered by 1002-sip) over ₹0 local path
  3. Outbound carrier trunk call: 1001-sip -> +919999000001 with custom X-Caller-ID: +918000001011
  4. Outbound carrier busy check: 1001-sip -> +919999000004 returns 486 Busy Here
"""

from __future__ import annotations

import hashlib
import os
import re
import socket
import sys
import threading
import time
import uuid
from pathlib import Path


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def parse_headers(msg: str) -> tuple[str, dict[str, list[str]], str]:
    if "\r\n\r\n" in msg:
        head, body = msg.split("\r\n\r\n", 1)
        lines = head.split("\r\n")
    else:
        head, body = msg.split("\n\n", 1) if "\n\n" in msg else (msg, "")
        lines = head.splitlines()
    start_line = lines[0]
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.setdefault(k.strip().lower(), []).append(v.strip())
    return start_line, headers, body


def get_hdr(headers: dict[str, list[str]], name: str, default: str = "") -> str:
    vals = headers.get(name.lower())
    return vals[0] if vals else default


def build_digest_header(
    hdr_name: str,
    challenge: str,
    method: str,
    uri: str,
    username: str,
    password: str,
) -> str:
    realm = re.search(r'realm="([^"]+)"', challenge).group(1)
    nonce = re.search(r'nonce="([^"]+)"', challenge).group(1)
    qop_match = re.search(r'qop="([^"]+)"', challenge)
    ha1 = md5(f"{username}:{realm}:{password}")
    ha2 = md5(f"{method}:{uri}")
    if qop_match and "auth" in qop_match.group(1):
        nc = "00000001"
        cnonce = uuid.uuid4().hex[:8]
        resp = md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        return (
            f'{hdr_name}: Digest username="{username}", realm="{realm}", '
            f'nonce="{nonce}", uri="{uri}", response="{resp}", '
            f'algorithm=MD5, qop=auth, nc={nc}, cnonce="{cnonce}"'
        )
    resp = md5(f"{ha1}:{nonce}:{ha2}")
    return (
        f'{hdr_name}: Digest username="{username}", realm="{realm}", '
        f'nonce="{nonce}", uri="{uri}", response="{resp}", algorithm=MD5'
    )


def dummy_sdp(ip: str, port: int) -> str:
    return (
        "v=0\r\n"
        f"o=- 1000 1000 IN IP4 {ip}\r\n"
        "s=CallHelperLab\r\n"
        f"c=IN IP4 {ip}\r\n"
        "t=0 0\r\n"
        f"m=audio {port} RTP/AVP 0 8\r\n"
        "a=rtpmap:0 PCMU/8000\r\n"
        "a=rtpmap:8 PCMA/8000\r\n"
        "a=sendrecv\r\n"
    )


class MiniSIPClient:
    def __init__(self, proxy_host: str, proxy_port: int, domain: str, user: str, password: str, local_ip: str):
        self.proxy = (proxy_host, proxy_port)
        self.domain = domain
        self.user = user
        self.password = password
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.local_ip = local_ip
        self.cseq = 1
        self.running = True
        self.responses: list[tuple[str, dict[str, list[str]], str]] = []
        self.requests: list[tuple[str, dict[str, list[str]], str]] = []
        self.lock = threading.Lock()
        self.auto_answer_event = threading.Event()
        self.auto_answer_info: dict[str, str] = {}
        self.thread = threading.Thread(target=self._recv_loop, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass

    def _send(self, raw: str) -> None:
        self.sock.sendto(raw.encode("utf-8"), self.proxy)

    def _recv_loop(self) -> None:
        while self.running:
            try:
                data, _ = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            text = data.decode("utf-8", errors="replace")
            start, hdrs, body = parse_headers(text)
            if start.startswith("SIP/2.0"):
                with self.lock:
                    self.responses.append((start, hdrs, body))
            else:
                with self.lock:
                    self.requests.append((start, hdrs, body))
                method = start.split(" ", 1)[0]
                if method == "OPTIONS":
                    self._reply_simple(hdrs, "200 OK")
                elif method == "INVITE":
                    self._handle_incoming_invite(hdrs)
                elif method == "BYE":
                    self._reply_simple(hdrs, "200 OK")

    def _reply_simple(self, hdrs: dict[str, list[str]], status: str) -> None:
        vias = "\r\n".join(f"Via: {v}" for v in hdrs.get("via", []))
        to_hdr = get_hdr(hdrs, "to")
        if "tag=" not in to_hdr:
            to_hdr = f"{to_hdr};tag={uuid.uuid4().hex[:8]}"
        msg = (
            f"SIP/2.0 {status}\r\n"
            f"{vias}\r\n"
            f"From: {get_hdr(hdrs, 'from')}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {get_hdr(hdrs, 'call-id')}\r\n"
            f"CSeq: {get_hdr(hdrs, 'cseq')}\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        self._send(msg)

    def _handle_incoming_invite(self, hdrs: dict[str, list[str]]) -> None:
        vias = "\r\n".join(f"Via: {v}" for v in hdrs.get("via", []))
        rr_lines = "\r\n".join(f"Record-Route: {r}" for r in hdrs.get("record-route", []))
        rr_block = f"{rr_lines}\r\n" if rr_lines else ""
        to_hdr = get_hdr(hdrs, "to")
        if "tag=" not in to_hdr:
            to_hdr = f"{to_hdr};tag={uuid.uuid4().hex[:8]}"
        self.auto_answer_info = {
            "from": get_hdr(hdrs, "from"),
            "call_id": get_hdr(hdrs, "call-id"),
            "x_route_path": get_hdr(hdrs, "x-route-path"),
            "pai": get_hdr(hdrs, "p-asserted-identity"),
        }
        # Send 180 Ringing then 200 OK
        ring = (
            f"SIP/2.0 180 Ringing\r\n"
            f"{vias}\r\n"
            f"{rr_block}"
            f"From: {get_hdr(hdrs, 'from')}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {get_hdr(hdrs, 'call-id')}\r\n"
            f"CSeq: {get_hdr(hdrs, 'cseq')}\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        self._send(ring)
        time.sleep(0.1)
        sdp = dummy_sdp(self.local_ip, 40002)
        ok = (
            f"SIP/2.0 200 OK\r\n"
            f"{vias}\r\n"
            f"{rr_block}"
            f"From: {get_hdr(hdrs, 'from')}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {get_hdr(hdrs, 'call-id')}\r\n"
            f"CSeq: {get_hdr(hdrs, 'cseq')}\r\n"
            f"Contact: <sip:{self.user}@{self.local_ip}:{self.port}>\r\n"
            "Content-Type: application/sdp\r\n"
            f"Content-Length: {len(sdp)}\r\n\r\n"
            f"{sdp}"
        )
        self._send(ok)
        self.auto_answer_event.set()

    def _wait_final(self, call_id: str, cseq_num: int, timeout: float = 8.0) -> tuple[int, str, dict[str, list[str]], str]:
        deadline = time.time() + timeout
        seen = 0
        while time.time() < deadline:
            with self.lock:
                snapshot = list(self.responses[seen:])
                seen = len(self.responses)
            for start, hdrs, body in snapshot:
                if get_hdr(hdrs, "call-id") != call_id:
                    continue
                cseq = get_hdr(hdrs, "cseq")
                if not cseq.startswith(f"{cseq_num} "):
                    continue
                code = int(start.split(" ")[1])
                if code >= 200:
                    return code, start, hdrs, body
            time.sleep(0.05)
        raise TimeoutError(f"Timeout waiting for final SIP reply to {call_id} CSeq {cseq_num}")

    def register(self, expires: int = 300) -> tuple[int, str]:
        call_id = f"reg-{self.user}-{uuid.uuid4().hex[:8]}@{self.local_ip}"
        uri = f"sip:{self.domain}"
        from_tag = uuid.uuid4().hex[:8]
        branch1 = f"z9hG4bK-{uuid.uuid4().hex[:12]}"
        c1 = self.cseq
        self.cseq += 1
        req1 = (
            f"REGISTER {uri} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch={branch1};rport\r\n"
            "Max-Forwards: 70\r\n"
            f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
            f"To: <sip:{self.user}@{self.domain}>\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {c1} REGISTER\r\n"
            f"Contact: <sip:{self.user}@{self.local_ip}:{self.port}>\r\n"
            f"Expires: {expires}\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        self._send(req1)
        code, start, hdrs, _ = self._wait_final(call_id, c1)
        if code in (401, 407):
            chal_hdr = "www-authenticate" if code == 401 else "proxy-authenticate"
            auth_name = "Authorization" if code == 401 else "Proxy-Authorization"
            auth_line = build_digest_header(
                auth_name, get_hdr(hdrs, chal_hdr), "REGISTER", uri, self.user, self.password
            )
            branch2 = f"z9hG4bK-{uuid.uuid4().hex[:12]}"
            c2 = self.cseq
            self.cseq += 1
            req2 = (
                f"REGISTER {uri} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch={branch2};rport\r\n"
                "Max-Forwards: 70\r\n"
                f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
                f"To: <sip:{self.user}@{self.domain}>\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {c2} REGISTER\r\n"
                f"Contact: <sip:{self.user}@{self.local_ip}:{self.port}>\r\n"
                f"{auth_line}\r\n"
                f"Expires: {expires}\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            self._send(req2)
            code, start, _, _ = self._wait_final(call_id, c2)
        return code, start

    def call(self, target: str, extra_headers: dict[str, str] | None = None, hold_sec: float = 1.0) -> tuple[int, str, str]:
        call_id = f"call-{self.user}-{uuid.uuid4().hex[:8]}@{self.local_ip}"
        uri = f"sip:{target}@{self.domain}"
        from_tag = uuid.uuid4().hex[:8]
        sdp = dummy_sdp(self.local_ip, 40000)
        extra = "".join(f"{k}: {v}\r\n" for k, v in (extra_headers or {}).items())

        def build_invite(cseq_num: int, auth_line: str = "") -> str:
            branch = f"z9hG4bK-{uuid.uuid4().hex[:12]}"
            auth_block = f"{auth_line}\r\n" if auth_line else ""
            return (
                f"INVITE {uri} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch={branch};rport\r\n"
                "Max-Forwards: 70\r\n"
                f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
                f"To: <sip:{target}@{self.domain}>\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {cseq_num} INVITE\r\n"
                f"Contact: <sip:{self.user}@{self.local_ip}:{self.port}>\r\n"
                f"{extra}"
                f"{auth_block}"
                "Content-Type: application/sdp\r\n"
                f"Content-Length: {len(sdp)}\r\n\r\n"
                f"{sdp}"
            )

        c1 = self.cseq
        self.cseq += 1
        self._send(build_invite(c1))
        code, start, hdrs, _ = self._wait_final(call_id, c1)

        if code in (401, 407):
            # Send ACK for 401/407 challenge
            ack1 = (
                f"ACK {uri} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch=z9hG4bK-{uuid.uuid4().hex[:12]};rport\r\n"
                "Max-Forwards: 70\r\n"
                f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
                f"To: {get_hdr(hdrs, 'to')}\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {c1} ACK\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            self._send(ack1)
            chal_hdr = "www-authenticate" if code == 401 else "proxy-authenticate"
            auth_name = "Authorization" if code == 401 else "Proxy-Authorization"
            auth_line = build_digest_header(
                auth_name, get_hdr(hdrs, chal_hdr), "INVITE", uri, self.user, self.password
            )
            c2 = self.cseq
            self.cseq += 1
            self._send(build_invite(c2, auth_line))
            code, start, hdrs, _ = self._wait_final(call_id, c2)
            active_cseq = c2
        else:
            active_cseq = c1

        to_hdr = get_hdr(hdrs, "to")
        contact_hdr = get_hdr(hdrs, "contact")
        m_contact = re.search(r"<(sip:[^>]+)>", contact_hdr)
        remote_target = m_contact.group(1) if m_contact else uri
        routes = list(reversed(hdrs.get("record-route", [])))
        route_block = "".join(f"Route: {r}\r\n" for r in routes)

        ack = (
            f"ACK {remote_target} SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch=z9hG4bK-{uuid.uuid4().hex[:12]};rport\r\n"
            "Max-Forwards: 70\r\n"
            f"{route_block}"
            f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
            f"To: {to_hdr}\r\n"
            f"Call-ID: {call_id}\r\n"
            f"CSeq: {active_cseq} ACK\r\n"
            "Content-Length: 0\r\n\r\n"
        )
        self._send(ack)

        if code == 200:
            time.sleep(hold_sec)
            c_bye = self.cseq
            self.cseq += 1
            bye = (
                f"BYE {remote_target} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {self.local_ip}:{self.port};branch=z9hG4bK-{uuid.uuid4().hex[:12]};rport\r\n"
                "Max-Forwards: 70\r\n"
                f"{route_block}"
                f"From: <sip:{self.user}@{self.domain}>;tag={from_tag}\r\n"
                f"To: {to_hdr}\r\n"
                f"Call-ID: {call_id}\r\n"
                f"CSeq: {c_bye} BYE\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            self._send(bye)
            try:
                self._wait_final(call_id, c_bye, timeout=4.0)
            except TimeoutError:
                pass
        return code, start, call_id


def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    env = load_env(env_path)
    proxy_host = os.environ.get("SIP_PROXY_HOST", "127.0.0.1")
    proxy_port = int(os.environ.get("SIP_PROXY_PORT", "5060"))
    local_ip = os.environ.get("SIP_LOCAL_IP", "127.0.0.1")
    domain = env["SIP_DOMAIN"]

    # Auto-detect outgoing local IP toward proxy if not overridden
    if local_ip == "auto":
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((proxy_host, proxy_port))
        local_ip = s.getsockname()[0]
        s.close()

    c1001_webrtc = MiniSIPClient(proxy_host, proxy_port, domain, "1001", env["SIP_PASS_1001"], local_ip)
    c1001_sip = MiniSIPClient(proxy_host, proxy_port, domain, "1001-sip", env["SIP_PASS_1001"], local_ip)
    c1002_sip = MiniSIPClient(proxy_host, proxy_port, domain, "1002-sip", env["SIP_PASS_1002"], local_ip)

    failed = False
    try:
        print("=== TEST 1: SIP Digest REGISTER via Kamailio ===")
        for label, client in [("1001 (webrtc)", c1001_webrtc), ("1001-sip", c1001_sip), ("1002-sip", c1002_sip)]:
            code, line = client.register()
            status = "PASS" if code == 200 else "FAIL"
            if code != 200:
                failed = True
            print(f"[{status}] REGISTER {label} -> {line}")

        print("\n=== TEST 2: Internal IP Call (1001-sip -> 1002, ₹0 local path) ===")
        code, line, cid = c1001_sip.call("1002", hold_sec=1.0)
        got_invite = c1002_sip.auto_answer_event.wait(timeout=2.0)
        ok = code == 200 and got_invite
        if not ok:
            failed = True
        print(f"[{'PASS' if ok else 'FAIL'}] INVITE 1001-sip -> 1002 => {line} (Call-ID={cid})")
        print(f"       Callee saw: {c1002_sip.auto_answer_info}")

        print("\n=== TEST 3: Outbound Mock Carrier Trunk (1001-sip -> +919999000001, custom CLI +918000001011) ===")
        code, line, cid = c1001_sip.call(
            "+919999000001",
            extra_headers={"X-Caller-ID": "+918000001011"},
            hold_sec=1.5,
        )
        ok = code == 200
        if not ok:
            failed = True
        print(f"[{'PASS' if ok else 'FAIL'}] INVITE 1001-sip -> +919999000001 => {line} (Call-ID={cid})")

        print("\n=== TEST 4: Outbound Mock Carrier Busy (1001-sip -> +919999000004 => 486 Busy Here) ===")
        code, line, cid = c1001_sip.call("+919999000004", hold_sec=0.5)
        ok = code == 486
        if not ok:
            failed = True
        print(f"[{'PASS' if ok else 'FAIL'}] INVITE 1001-sip -> +919999000004 => {line} (Call-ID={cid})")
    finally:
        for client in (c1001_webrtc, c1001_sip, c1002_sip):
            try:
                client.register(expires=0)
            except Exception:
                pass
        c1001_webrtc.close()
        c1001_sip.close()
        c1002_sip.close()

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
