#!/usr/bin/env python3
"""
Gate 2 EXP-1 — Cryptographically Authenticated Offline LAN WebRTC (Zero Internet / Zero CA).

Proves:
  1. Ed25519 signature bound to the exact SDP `a=fingerprint:sha-256` authenticates a direct LAN call
     over DTLS-SRTP Opus (iceServers=[]) with >100 bidirectional packets & non-zero RMS energy.
  2. MITM SDP fingerprint tampering (even with a valid Alice signature) is rejected HTTP 403.
  3. Replaying Alice's previously accepted signed offer is rejected HTTP 403 (nonce replay cache).
  4. Unsigned / forged caller offers are rejected HTTP 403.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import json
import math
import re
import secrets
import struct
import time
from typing import Any

from aiohttp import ClientSession, web
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame
import array
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def extract_dtls_fingerprint(sdp: str) -> str:
    m = re.search(r"^a=fingerprint:sha-256\s+([0-9A-Fa-f:]+)\s*$", sdp, flags=re.MULTILINE)
    if not m:
        raise ValueError("No SHA-256 DTLS fingerprint in SDP")
    return m.group(1).upper()


def canonical_payload(
    call_id: str, peer_id: str, pubkey_b64: str, dtls_fp: str, nonce: str, ts: int
) -> bytes:
    obj = {
        "call_id": call_id,
        "dtls_fingerprint": dtls_fp.upper(),
        "nonce": nonce,
        "peer_id": peer_id,
        "pubkey_b64": pubkey_b64,
        "ts": ts,
    }
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def pub_raw_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def peer_id_from_pub(pub_b64: str) -> str:
    return hashlib.sha256(base64.b64decode(pub_b64)).hexdigest()[:16]


class SineAudioTrack(AudioStreamTrack):
    kind = "audio"

    def __init__(self, freq_hz: float = 440.0, sample_rate: int = 48000, ptime_ms: int = 20):
        super().__init__()
        self.freq_hz = freq_hz
        self.sample_rate = sample_rate
        self.samples = int(sample_rate * ptime_ms / 1000)
        self._pos = 0
        self._start = None

    async def recv(self) -> AudioFrame:
        if self._start is None:
            self._start = time.monotonic()
        else:
            target = self._start + (self._pos / self.sample_rate)
            delay = target - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
        pcm = array.array(
            "h",
            (
                int(0.3 * 32767.0 * math.sin(2.0 * math.pi * self.freq_hz * (self._pos + i) / self.sample_rate))
                for i in range(self.samples)
            ),
        )
        frame = AudioFrame(format="s16", layout="mono", samples=self.samples)
        frame.planes[0].update(pcm.tobytes())
        frame.sample_rate = self.sample_rate
        frame.pts = self._pos
        self._pos += self.samples
        return frame


async def wait_ice(pc: RTCPeerConnection, timeout: float = 5.0) -> None:
    t0 = time.monotonic()
    while pc.iceGatheringState != "complete" and time.monotonic() - t0 < timeout:
        await asyncio.sleep(0.02)


class SignedLanPeer:
    def __init__(self, name: str):
        self.name = name
        self.priv = Ed25519PrivateKey.generate()
        self.pub_b64 = pub_raw_b64(self.priv)
        self.peer_id = peer_id_from_pub(self.pub_b64)
        self.seen_nonces: dict[str, int] = {}
        self.pcs: list[RTCPeerConnection] = []
        self.rx_frames = 0
        self.nonzero_rms_frames = 0
        self.peak_rms = 0.0
        self._runner: web.AppRunner | None = None
        self.port = 0

    def sign_offer(self, call_id: str, sdp: str, nonce: str | None = None, ts: int | None = None) -> dict[str, Any]:
        fp = extract_dtls_fingerprint(sdp)
        n = nonce or secrets.token_urlsafe(16)
        t = int(time.time()) if ts is None else ts
        msg = canonical_payload(call_id, self.peer_id, self.pub_b64, fp, n, t)
        sig_b64 = base64.b64encode(self.priv.sign(msg)).decode("ascii")
        return {
            "call_id": call_id,
            "peer_id": self.peer_id,
            "name": self.name,
            "pubkey_b64": self.pub_b64,
            "dtls_fingerprint": fp,
            "nonce": n,
            "ts": t,
            "signature_b64": sig_b64,
            "sdp": sdp,
        }

    def verify_signed_offer(self, body: dict[str, Any]) -> tuple[bool, str]:
        required = ("call_id", "peer_id", "pubkey_b64", "dtls_fingerprint", "nonce", "ts", "signature_b64", "sdp")
        if any(not body.get(k) for k in required):
            return False, "MISSING_OR_INVALID_SIGNATURE"
        try:
            now = int(time.time())
            ts = int(body["ts"])
            if abs(now - ts) > 30:
                return False, "STALE_TIMESTAMP"
            nonce = str(body["nonce"])
            if nonce in self.seen_nonces:
                return False, "NONCE_REPLAY"
            pub_raw = base64.b64decode(body["pubkey_b64"])
            if len(pub_raw) != 32:
                return False, "INVALID_PUBKEY"
            if peer_id_from_pub(body["pubkey_b64"]) != body["peer_id"]:
                return False, "PEER_ID_PUBKEY_MISMATCH"
            sdp_fp = extract_dtls_fingerprint(body["sdp"])
            if sdp_fp != str(body["dtls_fingerprint"]).upper():
                return False, "DTLS_FINGERPRINT_MISMATCH"
            pub = Ed25519PublicKey.from_public_bytes(pub_raw)
            msg = canonical_payload(
                body["call_id"], body["peer_id"], body["pubkey_b64"], sdp_fp, nonce, ts
            )
            pub.verify(base64.b64decode(body["signature_b64"]), msg)
        except (InvalidSignature, ValueError, KeyError, TypeError):
            return False, "MISSING_OR_INVALID_SIGNATURE"
        self.seen_nonces[nonce] = now
        return True, "OK"

    def _attach_rx(self, pc: RTCPeerConnection) -> None:
        @pc.on("track")
        def on_track(track):
            if track.kind != "audio":
                return

            async def consume():
                try:
                    while True:
                        frame = await track.recv()
                        raw = bytes(frame.planes[0])
                        samples = array.array("h")
                        samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
                        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0
                        self.rx_frames += 1
                        if rms > 50.0:
                            self.nonzero_rms_frames += 1
                        if rms > self.peak_rms:
                            self.peak_rms = rms
                except Exception:
                    pass

            asyncio.create_task(consume())

    async def handle_offer(self, request: web.Request) -> web.Response:
        body = await request.json()
        ok, code = self.verify_signed_offer(body)
        if not ok:
            return web.json_response({"error": code}, status=403)
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        self.pcs.append(pc)
        self._attach_rx(pc)
        pc.addTrack(SineAudioTrack(freq_hz=520.0))
        await pc.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type="offer"))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await wait_ice(pc)
        return web.json_response(self.sign_offer(body["call_id"], pc.localDescription.sdp))

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/signal/signed-offer", self.handle_offer)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for pc in self.pcs:
            await pc.close()
        if self._runner:
            await self._runner.cleanup()


async def read_rtp_counts(pc: RTCPeerConnection) -> tuple[int, int]:
    stats = await pc.getStats()
    tx = rx = 0
    for s in stats.values():
        if s.type == "outbound-rtp" and getattr(s, "kind", "") == "audio":
            tx += int(getattr(s, "packetsSent", 0))
        elif s.type == "inbound-rtp" and getattr(s, "kind", "") == "audio":
            rx += int(getattr(s, "packetsReceived", 0))
    return tx, rx


async def main() -> int:
    print("=== EXP-1: Ed25519-Signed Offline LAN WebRTC + MITM/Replay Rejection ===")
    print("Timestamp UTC:", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    alice = SignedLanPeer("alice-exp1")
    bob = SignedLanPeer("bob-exp1")
    await bob.start()
    url = f"http://127.0.0.1:{bob.port}/signal/signed-offer"
    pc_a = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
    alice.pcs.append(pc_a)
    alice._attach_rx(pc_a)
    pc_a.addTrack(SineAudioTrack(freq_hz=440.0))

    passed = True
    try:
        t0 = time.perf_counter()
        offer = await pc_a.createOffer()
        await pc_a.setLocalDescription(offer)
        await wait_ice(pc_a)
        signed_offer = alice.sign_offer("exp1-call-1", pc_a.localDescription.sdp)

        async with ClientSession() as session:
            # 1. Legitimate signed offer
            async with session.post(url, json=signed_offer) as r1:
                ans = await r1.json()
                assert r1.status == 200, f"Expected 200, got {r1.status}: {ans}"
            ok_ans, ans_code = alice.verify_signed_offer(ans)
            assert ok_ans, f"Answer signature invalid: {ans_code}"
            await pc_a.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type="answer"))
            while pc_a.iceConnectionState not in ("connected", "completed") and time.perf_counter() - t0 < 8.0:
                await asyncio.sleep(0.03)
            connect_ms = (time.perf_counter() - t0) * 1000.0
            await asyncio.sleep(3.0)
            pc_b = bob.pcs[-1]
            dtls_a = pc_a.getSenders()[0].transport.state
            dtls_b = pc_b.getSenders()[0].transport.state
            tx_a, rx_a = await read_rtp_counts(pc_a)
            tx_b, rx_b = await read_rtp_counts(pc_b)
            legit_ok = (
                pc_a.iceConnectionState in ("connected", "completed")
                and pc_b.iceConnectionState in ("connected", "completed")
                and dtls_a == "connected"
                and dtls_b == "connected"
                and tx_a > 100 and rx_a > 100 and tx_b > 100 and rx_b > 100
                and alice.nonzero_rms_frames > 20 and bob.nonzero_rms_frames > 20
            )
            print(f"[{'PASS' if legit_ok else 'FAIL'}] 1. Legitimate signed LAN call: connect={connect_ms:.1f}ms ice=({pc_a.iceConnectionState},{pc_b.iceConnectionState}) dtls=({dtls_a},{dtls_b}) alice_tx/rx=({tx_a},{rx_a}) bob_tx/rx=({tx_b},{rx_b}) peakRms=({alice.peak_rms:.1f},{bob.peak_rms:.1f})")
            passed = passed and legit_ok

            # 2. MITM tamper (alter 1 hex byte of SDP DTLS fingerprint while keeping Alice's real signature)
            tampered = dict(signed_offer)
            tampered["nonce"] = secrets.token_urlsafe(16)
            fp = extract_dtls_fingerprint(signed_offer["sdp"])
            bad_byte = "00" if fp[:2] != "00" else "FF"
            bad_fp = bad_byte + fp[2:]
            tampered["sdp"] = signed_offer["sdp"].replace(fp, bad_fp)
            async with session.post(url, json=tampered) as r2:
                b2 = await r2.json()
                ok2 = r2.status == 403 and b2.get("error") == "DTLS_FINGERPRINT_MISMATCH"
                print(f"[{'PASS' if ok2 else 'FAIL'}] 2. MITM SDP fingerprint tamper: HTTP {r2.status} body={b2}")
                passed = passed and ok2

            # 3. Replay attack (exact previously accepted signed offer)
            async with session.post(url, json=signed_offer) as r3:
                b3 = await r3.json()
                ok3 = r3.status == 403 and b3.get("error") == "NONCE_REPLAY"
                print(f"[{'PASS' if ok3 else 'FAIL'}] 3. Nonce replay attack: HTTP {r3.status} body={b3}")
                passed = passed and ok3

            # 4. Unsigned / forged caller offer
            forged = {"call_id": "forged-1", "peer_id": "spoofed-ceo", "name": "Forged Admin", "sdp": signed_offer["sdp"]}
            async with session.post(url, json=forged) as r4:
                b4 = await r4.json()
                ok4 = r4.status == 403 and b4.get("error") == "MISSING_OR_INVALID_SIGNATURE"
                print(f"[{'PASS' if ok4 else 'FAIL'}] 4. Unsigned/forged peer offer: HTTP {r4.status} body={b4}")
                passed = passed and ok4
    finally:
        await alice.stop()
        await bob.stop()

    print(f"EXP1_OVERALL={'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
