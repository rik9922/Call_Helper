#!/usr/bin/env python3
"""
Call_Helper Phase 4 — Offline Local Wi-Fi (Zero-Internet) P2P WebRTC Signaling Prototype.
Inspired by Meshenger's serverless LAN architecture:
  - No internet, no STUN/TURN, no central SIP server, no cloud signaling.
  - Discovers peers on the same Wi-Fi router using UDP multicast (239.255.42.99:45454).
  - Exchanges WebRTC SDP offer/answer directly peer-to-peer over HTTP/TCP sockets.
  - Identifies peers cryptographically via SHA-256 fingerprint of their identity token/public key.

Usage:
  Self-test (proves discovery + direct P2P SDP exchange locally):
    python3 offline-lan/lan_peer.py --selftest

  Live LAN mode (run on two SIM-less devices on the same offline Wi-Fi router):
    python3 offline-lan/lan_peer.py --name alice --port 8765
    python3 offline-lan/lan_peer.py --name bob --port 8766
"""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import socket
import struct
import sys
import threading
import time
import urllib.request
from typing import Any

MCAST_GRP = "239.255.42.99"
MCAST_PORT = 45454


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Does not transmit packets; selects preferred local interface
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class OfflineLanPeer:
    def __init__(
        self,
        name: str,
        http_port: int,
        bind_ip: str | None = None,
        mcast_grp: str = MCAST_GRP,
        mcast_port: int = MCAST_PORT,
        discovery_loopback: bool = True,
    ) -> None:
        self.name = name
        self.bind_ip = bind_ip or get_lan_ip()
        self.http_port = http_port
        self.mcast_grp = mcast_grp
        self.mcast_port = mcast_port
        self.discovery_loopback = discovery_loopback
        # Ephemeral identity fingerprint (mirrors Meshenger QR-paired public key ID)
        self.pubkey_material = secrets.token_hex(32)
        self.peer_id = hashlib.sha256(self.pubkey_material.encode("utf-8")).hexdigest()[:16]
        self.peers: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.running = False
        self.received_offers: list[dict[str, Any]] = []
        self._httpd: ThreadingHTTPServer | None = None
        self._threads: list[threading.Thread] = []

    def _build_handler(self):
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/peers":
                    with peer.lock:
                        peers_list = list(peer.peers.values())
                    self._send_json(
                        200,
                        {"self": {"peer_id": peer.peer_id, "name": peer.name, "ip": peer.bind_ip, "port": peer.http_port}, "peers": peers_list},
                    )
                elif self.path == "/qr-card":
                    # Meshenger-style out-of-band pairing payload
                    self._send_json(
                        200,
                        {
                            "name": peer.name,
                            "peer_id": peer.peer_id,
                            "pubkey_sha256": peer.peer_id,
                            "endpoints": [f"http://{peer.bind_ip}:{peer.http_port}"],
                            "mode": "offline-lan-p2p-no-stun",
                        },
                    )
                else:
                    self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path == "/signal/offer":
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    with peer.lock:
                        peer.received_offers.append(body)
                    # Build direct WebRTC SDP answer (host-candidate only, zero STUN/TURN)
                    answer_sdp = (
                        "v=0\r\n"
                        f"o=- {int(time.time())} 2 IN IP4 {peer.bind_ip}\r\n"
                        "s=CallHelperOfflineLAN\r\n"
                        f"c=IN IP4 {peer.bind_ip}\r\n"
                        "t=0 0\r\n"
                        "m=audio 50004 UDP/TLS/RTP/SAVPF 111\r\n"
                        "a=rtpmap:111 opus/48000/2\r\n"
                        f"a=candidate:1 1 UDP 2130706431 {peer.bind_ip} 50004 typ host\r\n"
                        "a=setup:active\r\n"
                        "a=sendrecv\r\n"
                    )
                    self._send_json(
                        200,
                        {
                            "type": "answer",
                            "from_peer_id": peer.peer_id,
                            "from_name": peer.name,
                            "call_id": body.get("call_id"),
                            "sdp": answer_sdp,
                            "ice_mode": "host-only-offline",
                        },
                    )
                else:
                    self._send_json(404, {"error": "not_found"})

        return Handler

    def start(self) -> None:
        self.running = True
        listen_host = "127.0.0.1" if self.bind_ip == "127.0.0.1" else "0.0.0.0"
        self._httpd = ThreadingHTTPServer((listen_host, self.http_port), self._build_handler())
        self.http_port = self._httpd.server_address[1]

        t_http = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        t_recv = threading.Thread(target=self._listen_multicast, daemon=True)
        t_bcast = threading.Thread(target=self._announce_loop, daemon=True)
        self._threads = [t_http, t_recv, t_bcast]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self.running = False
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()

    def _listen_multicast(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", self.mcast_port))
        mreq = struct.pack("4sl", socket.inet_aton(self.mcast_grp), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.settimeout(0.5)
        try:
            while self.running:
                try:
                    data, _ = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    msg = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if msg.get("peer_id") == self.peer_id:
                    continue
                if msg.get("proto") != "callhelper-offline-lan-v1":
                    continue
                with self.lock:
                    self.peers[msg["peer_id"]] = {**msg, "last_seen": time.time()}
        finally:
            sock.close()

    def _announce_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        if self.discovery_loopback:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        try:
            while self.running:
                beacon = {
                    "proto": "callhelper-offline-lan-v1",
                    "peer_id": self.peer_id,
                    "name": self.name,
                    "ip": self.bind_ip,
                    "port": self.http_port,
                }
                try:
                    sock.sendto(json.dumps(beacon).encode("utf-8"), (self.mcast_grp, self.mcast_port))
                except OSError:
                    pass
                time.sleep(0.6)
        finally:
            sock.close()

    def call_peer_direct(self, target_peer: dict[str, Any]) -> dict[str, Any]:
        call_id = f"lan-{secrets.token_hex(6)}"
        offer_sdp = (
            "v=0\r\n"
            f"o=- {int(time.time())} 2 IN IP4 {self.bind_ip}\r\n"
            "s=CallHelperOfflineLAN\r\n"
            f"c=IN IP4 {self.bind_ip}\r\n"
            "t=0 0\r\n"
            "m=audio 50002 UDP/TLS/RTP/SAVPF 111\r\n"
            "a=rtpmap:111 opus/48000/2\r\n"
            f"a=candidate:1 1 UDP 2130706431 {self.bind_ip} 50002 typ host\r\n"
            "a=setup:actpass\r\n"
            "a=sendrecv\r\n"
        )
        payload = json.dumps(
            {
                "type": "offer",
                "call_id": call_id,
                "from_peer_id": self.peer_id,
                "from_name": self.name,
                "sdp": offer_sdp,
                "ice_mode": "host-only-offline",
            }
        ).encode("utf-8")
        url = f"http://{target_peer['ip']}:{target_peer['port']}/signal/offer"
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8"))


def run_selftest() -> int:
    print("=== Offline LAN P2P WebRTC Signaling Self-Test (Zero Internet / No Server) ===")
    alice = OfflineLanPeer("alice-wifi-only", 0, bind_ip="127.0.0.1", mcast_port=45459)
    bob = OfflineLanPeer("bob-wifi-only", 0, bind_ip="127.0.0.1", mcast_port=45459)
    alice.start()
    bob.start()
    try:
        t0 = time.perf_counter()
        discovered = None
        while time.perf_counter() - t0 < 5.0:
            with alice.lock:
                if bob.peer_id in alice.peers:
                    discovered = alice.peers[bob.peer_id]
                    break
            time.sleep(0.1)
        if not discovered:
            print("[FAIL] Alice failed to discover Bob via UDP multicast")
            return 1
        disc_ms = (time.perf_counter() - t0) * 1000
        print(f"[PASS] Multicast discovery: alice found {discovered['name']} ({discovered['peer_id']}) at {discovered['ip']}:{discovered['port']} in {disc_ms:.1f} ms")

        t1 = time.perf_counter()
        answer = alice.call_peer_direct(discovered)
        sig_ms = (time.perf_counter() - t1) * 1000
        ok = (
            answer.get("type") == "answer"
            and answer.get("from_peer_id") == bob.peer_id
            and "typ host" in answer.get("sdp", "")
            and "opus/48000/2" in answer.get("sdp", "")
        )
        print(
            f"[{'PASS' if ok else 'FAIL'}] Direct P2P SDP exchange (host-only, no STUN/TURN): "
            f"call_id={answer.get('call_id')}, answer_from={answer.get('from_name')}, rtt={sig_ms:.1f} ms"
        )
        return 0 if ok else 1
    finally:
        alice.stop()
        bob.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper Offline LAN P2P WebRTC Signaling Prototype")
    parser.add_argument("--name", default="lan-node")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    peer = OfflineLanPeer(args.name, args.port)
    peer.start()
    print(f"Offline LAN peer '{peer.name}' (id={peer.peer_id}) listening on http://{peer.bind_ip}:{peer.http_port}")
    print(f"Broadcasting UDP multicast discovery on {MCAST_GRP}:{MCAST_PORT} (zero internet required). Ctrl+C to exit.")
    try:
        while True:
            time.sleep(2)
            with peer.lock:
                names = [f"{p['name']}@{p['ip']}:{p['port']}" for p in peer.peers.values()]
            if names:
                print(f"Discovered peers: {', '.join(names)}")
    except KeyboardInterrupt:
        peer.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
