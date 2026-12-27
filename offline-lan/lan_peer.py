#!/usr/bin/env python3
"""
Call_Helper Gate 6 — Authenticated Offline Local Wi-Fi (Zero-Internet) P2P WebRTC Audio Node.

Closes DEF-11 (removed blind TLS bypass) and DEF-12 (mandatory Ed25519 identity + DTLS fingerprint binding):
  - Zero internet, zero Kamailio, zero Asterisk, zero external STUN/TURN servers.
  - Real RFC 8032 Ed25519 identity; deterministic peer_id = sha256(raw_32B_pubkey)[:16].
  - Signed UDP multicast discovery (239.255.42.99:45454, TTL=1, proto=callhelper-offline-lan-v3).
  - Automatic macOS mDNS/DNS-SD advertisement (`_callhelper._tcp.`) via `/usr/bin/dns-sd`.
  - Mandatory Ed25519 signature over canonical {call_id, dtls_fingerprint, nonce, peer_id, pubkey_b64, ts}
    with nonce replay cache, 30 s freshness window, and optional `--require-paired` allowlist.
  - Real TLS verification using `mkcert` rootCA.pem (or LAN_CA_CERT / system CAs); never disables cert checks.
  - Real DTLS-SRTP encrypted Opus audio via aiortc (host-candidate-only LAN ICE).
  - Self-contained zero-CDN light-theme browser UI served at GET / (signs/verifies via local Ed25519 helpers).

Modes:
  1. Headless CLI selftest (HTTPS TLS + signed Opus call + 6/6 attack rejection proofs):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --selftest
  2. Live HTTPS node (auto-uses infra/certs/localhost+lan*.pem):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --name alice --port 8765
  3. Debug HTTP node (loopback CLI only):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --name bob --port 8766 --no-tls
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import quote
import uuid

from aiohttp import ClientSession, TCPConnector, web
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
import av
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

MCAST_GRP = "239.255.42.99"
MCAST_PORT = 45454
BEACON_PROTO = "callhelper-offline-lan-v3"
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = 960  # 20 ms @ 48 kHz
MAX_CLOCK_SKEW_SECONDS = 30
NONCE_TTL_SECONDS = 120
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CERT = REPO_ROOT / "infra" / "certs" / "localhost+lan.pem"
DEFAULT_KEY = REPO_ROOT / "infra" / "certs" / "localhost+lan-key.pem"


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def extract_dtls_fingerprint(sdp: str) -> str:
    m = re.search(r"^a=fingerprint:sha-256\s+([0-9A-Fa-f:]+)\s*$", sdp, flags=re.MULTILINE)
    if not m:
        raise ValueError("No SHA-256 DTLS fingerprint in SDP")
    return m.group(1).upper()


def pub_raw_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def peer_id_from_pub(pub_b64: str) -> str:
    raw = base64.b64decode(pub_b64, validate=True)
    if len(raw) != 32:
        raise ValueError("Ed25519 public key must be exactly 32 raw bytes")
    return hashlib.sha256(raw).hexdigest()[:16]


def canonical_payload(
    call_id: str, peer_id: str, pubkey_b64: str, dtls_fp: str, nonce: str, ts: int
) -> bytes:
    obj = {
        "call_id": call_id,
        "dtls_fingerprint": dtls_fp.upper(),
        "nonce": nonce,
        "peer_id": peer_id,
        "pubkey_b64": pubkey_b64,
        "ts": int(ts),
    }
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def canonical_beacon(
    peer_id: str, name: str, ip: str, port: int, scheme: str, pubkey_b64: str, ts: int
) -> bytes:
    obj = {
        "ip": ip,
        "name": name,
        "peer_id": peer_id,
        "port": int(port),
        "pubkey_b64": pubkey_b64,
        "scheme": scheme,
        "ts": int(ts),
    }
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_client_ssl_context(ca_file: Path | None = None) -> ssl.SSLContext:
    """Build a strict verifying SSLContext using LAN_CA_CERT, mkcert rootCA.pem, or system CAs."""
    candidates: list[Path] = []
    if ca_file is not None:
        candidates.append(ca_file)
    env_ca = os.environ.get("LAN_CA_CERT", "").strip()
    if env_ca:
        candidates.append(Path(env_ca))
    try:
        proc = subprocess.run(["mkcert", "-CAROOT"], capture_output=True, text=True, timeout=3, check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            candidates.append(Path(proc.stdout.strip()) / "rootCA.pem")
    except Exception:
        pass
    for c in candidates:
        if c.exists():
            return ssl.create_default_context(cafile=str(c))
    return ssl.create_default_context()


def build_pairing_uri(peer_id: str, pubkey_b64: str, name: str, ip: str, port: int, scheme: str = "https") -> str:
    return (
        f"callhelper-lan://pair?peer_id={quote(peer_id)}"
        f"&pubkey={quote(pubkey_b64, safe='')}"
        f"&name={quote(name)}"
        f"&ip={quote(ip)}&port={int(port)}&scheme={quote(scheme)}"
    )


class ToneAudioTrack(MediaStreamTrack):
    """Generates a continuous 440 Hz sine wave (s16 mono, 48 kHz, 20 ms frames)."""

    kind = "audio"

    def __init__(self, freq_hz: float = 440.0, amplitude: float = 0.25) -> None:
        super().__init__()
        self.freq_hz = freq_hz
        self.amplitude = amplitude
        self._pts = 0
        self._start: float | None = None
        self._time_base = Fraction(1, SAMPLE_RATE)

    async def recv(self) -> av.AudioFrame:
        if self._start is None:
            self._start = time.monotonic()
        else:
            target_t = self._start + (self._pts / SAMPLE_RATE)
            wait = target_t - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)

        pcm = bytearray(SAMPLES_PER_FRAME * 2)
        two_pi_f = 2.0 * math.pi * self.freq_hz / SAMPLE_RATE
        amp = int(32767 * self.amplitude)
        for i in range(SAMPLES_PER_FRAME):
            sample = int(amp * math.sin(two_pi_f * (self._pts + i)))
            struct.pack_into("<h", pcm, i * 2, sample)

        frame = av.AudioFrame(format="s16", layout="mono", samples=SAMPLES_PER_FRAME)
        frame.planes[0].update(bytes(pcm))
        frame.sample_rate = SAMPLE_RATE
        frame.pts = self._pts
        frame.time_base = self._time_base
        self._pts += SAMPLES_PER_FRAME
        return frame


class AudioReceiverMetrics:
    def __init__(self) -> None:
        self.decoded_frames = 0
        self.nonzero_rms_frames = 0
        self.last_rms = 0.0
        self.peak_rms = 0.0

    def record_frame(self, frame: av.AudioFrame) -> None:
        raw = bytes(frame.planes[0])
        if not raw:
            return
        fmt_name = frame.format.name
        samples: list[float] = []
        if fmt_name in ("s16", "s16p"):
            usable = len(raw) - (len(raw) % 2)
            for (val,) in struct.iter_unpack("<h", raw[:usable]):
                samples.append(float(val))
        elif fmt_name in ("flt", "fltp"):
            usable = len(raw) - (len(raw) % 4)
            for (val,) in struct.iter_unpack("<f", raw[:usable]):
                samples.append(float(val) * 32767.0)
        else:
            return
        if not samples:
            return
        mean_sq = sum(v * v for v in samples) / len(samples)
        rms = math.sqrt(mean_sq)
        self.decoded_frames += 1
        self.last_rms = rms
        if rms > self.peak_rms:
            self.peak_rms = rms
        if rms > 1.0:
            self.nonzero_rms_frames += 1


async def wait_ice_gathering_complete(pc: RTCPeerConnection, timeout: float = 4.0) -> None:
    if pc.iceGatheringState == "complete":
        return
    done = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def _on_state() -> None:
        if pc.iceGatheringState == "complete":
            done.set()

    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


async def extract_pc_metrics(pc: RTCPeerConnection, rx_metrics: AudioReceiverMetrics) -> dict[str, Any]:
    stats = await pc.getStats()
    packets_sent = 0
    bytes_sent = 0
    packets_received = 0
    bytes_received = 0
    packets_lost = 0
    codec = "-"

    for report in stats.values():
        rtype = getattr(report, "type", "")
        if rtype == "outbound-rtp" and getattr(report, "kind", "") == "audio":
            packets_sent += int(getattr(report, "packetsSent", 0) or 0)
            bytes_sent += int(getattr(report, "bytesSent", 0) or 0)
        elif rtype == "inbound-rtp" and getattr(report, "kind", "") == "audio":
            packets_received += int(getattr(report, "packetsReceived", 0) or 0)
            bytes_received += int(getattr(report, "bytesReceived", 0) or 0)
            packets_lost += int(getattr(report, "packetsLost", 0) or 0)
        elif rtype == "codec":
            mime = getattr(report, "mimeType", "")
            if mime and "audio" in mime.lower():
                codec = mime

    dtls_state = "unknown"
    for transceiver in pc.getTransceivers():
        if transceiver.sender and transceiver.sender.transport:
            dtls_state = transceiver.sender.transport.state
            break

    if codec == "-" and pc.remoteDescription and pc.remoteDescription.sdp:
        for line in pc.remoteDescription.sdp.splitlines():
            if line.startswith("a=rtpmap:") and "opus/" in line.lower():
                codec = "audio/opus"
                break
            if line.startswith("a=rtpmap:") and "pcmu/" in line.lower() and codec == "-":
                codec = "audio/PCMU"

    return {
        "iceConnectionState": pc.iceConnectionState,
        "connectionState": pc.connectionState,
        "dtlsState": dtls_state,
        "codec": codec,
        "packetsSent": packets_sent,
        "bytesSent": bytes_sent,
        "packetsReceived": packets_received,
        "bytesReceived": bytes_received,
        "packetsLost": packets_lost,
        "decodedFrames": rx_metrics.decoded_frames,
        "nonzeroRmsFrames": rx_metrics.nonzero_rms_frames,
        "lastRms": round(rx_metrics.last_rms, 2),
        "peakRms": round(rx_metrics.peak_rms, 2),
    }


def build_offline_html(self_info: dict[str, Any]) -> str:
    """Zero-CDN, 100% self-contained light-theme WebRTC UI with Ed25519 envelope signing/verification."""
    name = self_info["name"]
    peer_id = self_info["peer_id"]
    ip = self_info["ip"]
    port = self_info["port"]
    scheme = self_info["scheme"]
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Call_Helper Authenticated Offline LAN — {name}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%232563eb'/%3E%3C/svg%3E" />
<style>
  :root {{ --bg:#f8fafc; --card:#fff; --border:#e2e8f0; --fg:#0f172a; --muted:#64748b; --blue:#2563eb; --green:#059669; --red:#dc2626; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; background:var(--bg); color:var(--fg); padding:24px; }}
  .wrap {{ max-width:900px; margin:0 auto; display:grid; gap:16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:16px; padding:20px; }}
  .row {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }}
  .title {{ font-size:18px; font-weight:700; margin:0; }}
  .sub {{ font-size:12px; color:var(--muted); margin:4px 0 0; }}
  .badge {{ display:inline-flex; align-items:center; gap:6px; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; border:1px solid #a7f3d0; background:#ecfdf5; color:#065f46; }}
  .mono {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }}
  .peers {{ display:grid; gap:10px; margin-top:12px; }}
  .peer {{ display:flex; align-items:center; justify-content:space-between; gap:12px; padding:12px 14px; border:1px solid var(--border); border-radius:12px; background:#f8fafc; }}
  button {{ border:0; border-radius:10px; padding:8px 14px; font-size:13px; font-weight:600; cursor:pointer; }}
  .btn-call {{ background:var(--green); color:#fff; }}
  .btn-hang {{ background:var(--red); color:#fff; }}
  .btn-sec {{ background:#fff; color:var(--fg); border:1px solid #cbd5e1; }}
  .btn-ans {{ background:var(--blue); color:#fff; }}
  button:disabled {{ opacity:0.45; cursor:not-allowed; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin-top:12px; }}
  .stat {{ background:#f8fafc; border:1px solid var(--border); border-radius:12px; padding:10px 12px; }}
  .stat-k {{ font-size:11px; text-transform:uppercase; color:var(--muted); letter-spacing:.04em; }}
  .stat-v {{ font-size:14px; font-weight:700; margin-top:4px; font-variant-numeric:tabular-nums; }}
  .incoming {{ background:#eff6ff; border:1px solid #bfdbfe; border-radius:12px; padding:14px; display:flex; align-items:center; justify-content:space-between; gap:12px; }}
  .hidden {{ display:none !important; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card row">
    <div>
      <h1 class="title">Call_Helper · Authenticated Offline LAN P2P</h1>
      <p class="sub">Zero-Internet · Ed25519-Bound DTLS Fingerprint · Direct SRTP Opus</p>
    </div>
    <span class="badge">E2EE VERIFIED · ₹0</span>
  </div>

  <div class="card grid" style="margin-top:0">
    <div class="stat"><div class="stat-k">Display Name</div><div class="stat-v" id="self-name">{name}</div></div>
    <div class="stat"><div class="stat-k">Ed25519 Peer ID</div><div class="stat-v mono" id="self-id">{peer_id}</div></div>
    <div class="stat"><div class="stat-k">Local Endpoint</div><div class="stat-v mono">{scheme}://{ip}:{port}</div></div>
    <div class="stat"><div class="stat-k">Security</div><div class="stat-v">Ed25519 + DTLS</div></div>
  </div>

  <div class="card">
    <div class="row">
      <h2 class="title" style="font-size:15px">Verified Peers on Same Wi-Fi</h2>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <span class="sub" id="status-text">Scanning signed UDP multicast & mDNS…</span>
        <button class="btn-call" id="btn-call-local-aiortc" data-testid="call-local-aiortc">Call Local AIORTC Node</button>
      </div>
    </div>
    <div class="peers" id="peers-list">
      <p class="sub">Waiting for nearby verified LAN peers…</p>
    </div>
  </div>

  <div class="card">
    <div class="row">
      <h2 class="title" style="font-size:15px">Direct WebRTC Call</h2>
      <span class="mono" id="call-phase">IDLE</span>
    </div>

    <div id="incoming-box" class="incoming hidden" style="margin-top:12px">
      <div>
        <div class="stat-k" style="color:#1d4ed8">Verified Incoming Direct LAN Call</div>
        <div style="font-weight:700" id="incoming-name">-</div>
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn-ans" id="btn-answer">Answer</button>
        <button class="btn-hang" id="btn-reject">Reject</button>
      </div>
    </div>

    <div id="active-box" class="hidden" style="margin-top:12px">
      <div class="row">
        <div>
          <div class="sub">Connected peer</div>
          <div style="font-weight:700;font-size:16px" id="active-name">-</div>
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn-sec" id="btn-mute">Mute</button>
          <button class="btn-hang" id="btn-hangup">Hangup</button>
        </div>
      </div>
    </div>

    <div class="grid">
      <div class="stat"><div class="stat-k">ICE State</div><div class="stat-v" id="st-ice">none</div></div>
      <div class="stat"><div class="stat-k">Codec</div><div class="stat-v" id="st-codec">-</div></div>
      <div class="stat"><div class="stat-k">RTT</div><div class="stat-v" id="st-rtt">-</div></div>
      <div class="stat"><div class="stat-k">TX Packets</div><div class="stat-v" id="st-tx">0</div></div>
      <div class="stat"><div class="stat-k">RX Packets</div><div class="stat-v" id="st-rx">0</div></div>
      <div class="stat"><div class="stat-k">Remote Audio</div><div class="stat-v" id="st-bytes">0 B</div></div>
    </div>
    <audio id="remote-audio" autoplay playsinline></audio>
  </div>
</div>

<script>
(() => {{
  let pc = null;
  let localStream = null;
  let statsTimer = null;
  let pendingOffer = null;
  let muted = false;
  let callPhase = "IDLE";
  const selfInfo = {json.dumps(self_info)};

  const state = {{
    phase: "IDLE",
    iceConnectionState: "none",
    connectionState: "none",
    codec: "-",
    rttMs: null,
    packetsSent: 0,
    bytesSent: 0,
    packetsReceived: 0,
    bytesReceived: 0,
    discoveredPeers: [],
  }};
  window.__OFFLINE_LAN__ = state;

  function setPhase(p, remoteName) {{
    callPhase = p;
    state.phase = p;
    document.getElementById("call-phase").textContent = p;
    document.getElementById("incoming-box").classList.toggle("hidden", p !== "INCOMING");
    document.getElementById("active-box").classList.toggle("hidden", p !== "OUTGOING" && p !== "ESTABLISHED");
    if (p === "INCOMING") document.getElementById("incoming-name").textContent = remoteName || "Peer";
    if (p === "OUTGOING" || p === "ESTABLISHED") document.getElementById("active-name").textContent = remoteName || "Peer";
  }}

  async function waitIce(peerConn) {{
    if (peerConn.iceGatheringState === "complete") return;
    await new Promise((resolve) => {{
      const timer = setTimeout(resolve, 3000);
      peerConn.addEventListener("icegatheringstatechange", () => {{
        if (peerConn.iceGatheringState === "complete") {{
          clearTimeout(timer);
          resolve();
        }}
      }});
    }});
  }}

  function startStats(peerConn) {{
    if (statsTimer) clearInterval(statsTimer);
    statsTimer = setInterval(async () => {{
      if (!peerConn || peerConn.connectionState === "closed") return;
      const report = await peerConn.getStats();
      let txP = 0, txB = 0, rxP = 0, rxB = 0, rtt = null, codec = "-";
      const codecs = new Map();
      report.forEach((s) => {{ if (s.type === "codec") codecs.set(s.id, s.mimeType); }});
      report.forEach((s) => {{
        if (s.type === "outbound-rtp" && s.kind === "audio") {{
          txP += s.packetsSent || 0;
          txB += s.bytesSent || 0;
          if (s.codecId && codecs.has(s.codecId)) codec = codecs.get(s.codecId);
        }} else if (s.type === "inbound-rtp" && s.kind === "audio") {{
          rxP += s.packetsReceived || 0;
          rxB += s.bytesReceived || 0;
          if (codec === "-" && s.codecId && codecs.has(s.codecId)) codec = codecs.get(s.codecId);
        }} else if (s.type === "candidate-pair" && (s.selected || (s.state === "succeeded" && s.nominated))) {{
          if (typeof s.currentRoundTripTime === "number") rtt = Math.round(s.currentRoundTripTime * 1000 * 10) / 10;
        }}
      }});
      state.iceConnectionState = peerConn.iceConnectionState;
      state.connectionState = peerConn.connectionState;
      state.codec = codec;
      state.rttMs = rtt;
      state.packetsSent = txP;
      state.bytesSent = txB;
      state.packetsReceived = rxP;
      state.bytesReceived = rxB;
      document.getElementById("st-ice").textContent = peerConn.iceConnectionState;
      document.getElementById("st-codec").textContent = codec;
      document.getElementById("st-rtt").textContent = rtt !== null ? rtt + " ms" : "-";
      document.getElementById("st-tx").textContent = String(txP);
      document.getElementById("st-rx").textContent = String(rxP);
      document.getElementById("st-bytes").textContent = rxB + " B";
    }}, 500);
  }}

  function cleanupCall() {{
    if (statsTimer) {{ clearInterval(statsTimer); statsTimer = null; }}
    if (pc) {{ try {{ pc.close(); }} catch {{}} pc = null; }}
    if (localStream) {{ localStream.getTracks().forEach((t) => t.stop()); localStream = null; }}
    pendingOffer = null;
    muted = false;
    document.getElementById("btn-mute").textContent = "Mute";
    document.getElementById("remote-audio").srcObject = null;
    setPhase("IDLE");
  }}

  async function buildPeerConn(remoteName) {{
    const peerConn = new RTCPeerConnection({{ iceServers: [] }});
    localStream = await navigator.mediaDevices.getUserMedia({{ audio: true, video: false }});
    localStream.getTracks().forEach((t) => peerConn.addTrack(t, localStream));
    peerConn.ontrack = (ev) => {{
      const el = document.getElementById("remote-audio");
      el.srcObject = ev.streams[0];
      el.play().catch(() => {{}});
    }};
    peerConn.oniceconnectionstatechange = () => {{
      state.iceConnectionState = peerConn.iceConnectionState;
      document.getElementById("st-ice").textContent = peerConn.iceConnectionState;
      if (peerConn.iceConnectionState === "connected" || peerConn.iceConnectionState === "completed") {{
        setPhase("ESTABLISHED", remoteName);
      }} else if (peerConn.iceConnectionState === "closed" || peerConn.iceConnectionState === "failed") {{
        cleanupCall();
      }}
    }};
    pc = peerConn;
    startStats(peerConn);
    return peerConn;
  }}

  async function signEnvelope(callId, sdp, type) {{
    const r = await fetch("/api/sign-envelope", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ call_id: callId, sdp, type }}),
    }});
    if (!r.ok) throw new Error("Failed signing envelope (" + r.status + ")");
    return await r.json();
  }}

  async function verifyEnvelope(envelope) {{
    const r = await fetch("/api/verify-envelope", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(envelope),
    }});
    return r.ok;
  }}

  async function callPeer(peer, forceAiortc = false) {{
    setPhase("OUTGOING", peer.name);
    const peerConn = await buildPeerConn(peer.name);
    const offer = await peerConn.createOffer();
    await peerConn.setLocalDescription(offer);
    await waitIce(peerConn);

    const callId = "lan-" + Math.random().toString(16).slice(2, 10);
    const signedOffer = await signEnvelope(callId, peerConn.localDescription.sdp, "offer");

    const qs = forceAiortc ? "?target=aiortc" : "";
    const url = `${{peer.scheme || selfInfo.scheme}}://${{peer.ip}}:${{peer.port}}/signal/offer${{qs}}`;
    const res = await fetch(url, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(signedOffer),
    }});
    if (!res.ok) {{
      document.getElementById("status-text").textContent = "Call rejected/failed (" + res.status + ")";
      cleanupCall();
      return;
    }}
    const ans = await res.json();
    const verified = await verifyEnvelope(ans);
    if (!verified) {{
      document.getElementById("status-text").textContent = "Rejected untrusted answer signature!";
      cleanupCall();
      return;
    }}
    await peerConn.setRemoteDescription(new RTCSessionDescription({{ type: "answer", sdp: ans.sdp }}));
    setPhase("ESTABLISHED", peer.name);
  }}

  document.getElementById("btn-call-local-aiortc").onclick = () => {{
    if (callPhase !== "IDLE") return;
    callPeer({{ name: selfInfo.name + " (aiortc)", ip: selfInfo.ip, port: selfInfo.port, scheme: selfInfo.scheme }}, true);
  }};

  document.getElementById("btn-answer").onclick = async () => {{
    if (!pendingOffer) return;
    const offer = pendingOffer;
    const peerConn = await buildPeerConn(offer.name || offer.from_name || "Peer");
    await peerConn.setRemoteDescription(new RTCSessionDescription({{ type: "offer", sdp: offer.sdp }}));
    const answer = await peerConn.createAnswer();
    await peerConn.setLocalDescription(answer);
    await waitIce(peerConn);
    const signedAns = await signEnvelope(offer.call_id, peerConn.localDescription.sdp, "answer");
    await fetch("/api/answer", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(signedAns),
    }});
    pendingOffer = null;
    setPhase("ESTABLISHED", offer.name || offer.from_name || "Peer");
  }};

  document.getElementById("btn-reject").onclick = async () => {{
    if (pendingOffer) {{
      await fetch("/api/reject", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ call_id: pendingOffer.call_id }}),
      }});
    }}
    cleanupCall();
  }};

  document.getElementById("btn-hangup").onclick = cleanupCall;
  document.getElementById("btn-mute").onclick = () => {{
    if (!localStream) return;
    muted = !muted;
    localStream.getAudioTracks().forEach((t) => {{ t.enabled = !muted; }});
    document.getElementById("btn-mute").textContent = muted ? "Unmute" : "Mute";
  }};

  async function pollPeersAndCalls() {{
    try {{
      const pRes = await fetch("/api/peers?browser=1");
      const pData = await pRes.json();
      state.discoveredPeers = pData.peers || [];
      const list = document.getElementById("peers-list");
      list.innerHTML = "";
      if (state.discoveredPeers.length === 0) {{
        const p = document.createElement("p");
        p.className = "sub";
        p.textContent = "Waiting for nearby verified LAN peers…";
        list.appendChild(p);
      }} else {{
        document.getElementById("status-text").textContent = state.discoveredPeers.length + " verified peer(s) online";
        for (const peer of state.discoveredPeers) {{
          const row = document.createElement("div");
          row.className = "peer";
          row.innerHTML = `<div><div style="font-weight:600;font-size:14px">${{peer.name}}</div><div class="mono" style="color:#64748b">${{peer.peer_id}} · ${{peer.ip}}:${{peer.port}}</div></div>`;
          const btn = document.createElement("button");
          btn.className = "btn-call";
          btn.textContent = "Call";
          btn.dataset.peerName = peer.name;
          btn.disabled = callPhase !== "IDLE";
          btn.onclick = () => callPeer(peer);
          row.appendChild(btn);
          list.appendChild(row);
        }}
      }}

      if (callPhase === "IDLE") {{
        const iRes = await fetch("/api/incoming");
        const iData = await iRes.json();
        if (iData.offer) {{
          pendingOffer = iData.offer;
          setPhase("INCOMING", iData.offer.name || iData.offer.from_name || "Peer");
        }}
      }}
    }} catch {{}}
  }}

  setInterval(pollPeersAndCalls, 600);
  pollPeersAndCalls();
}})();
</script>
</body>
</html>
"""


class OfflineLanNode:
    def __init__(
        self,
        name: str,
        port: int = 8765,
        bind_ip: str | None = None,
        use_tls: bool = True,
        cert_file: Path = DEFAULT_CERT,
        key_file: Path = DEFAULT_KEY,
        ca_file: Path | None = None,
        mcast_grp: str = MCAST_GRP,
        mcast_port: int = MCAST_PORT,
        freq_hz: float = 440.0,
        require_paired: bool = False,
        trusted_peers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.bind_ip = bind_ip or get_lan_ip()
        self.port = port
        self.use_tls = use_tls
        self.scheme = "https" if use_tls else "http"
        self.cert_file = cert_file
        self.key_file = key_file
        self.ca_file = ca_file
        self.mcast_grp = mcast_grp
        self.mcast_port = mcast_port
        self.freq_hz = freq_hz
        self.require_paired = require_paired

        # Real RFC 8032 Ed25519 identity (DEF-12)
        self.priv_key = Ed25519PrivateKey.generate()
        self.pub_b64 = pub_raw_b64(self.priv_key)
        self.peer_id = peer_id_from_pub(self.pub_b64)
        self.seen_nonces: dict[str, int] = {}
        self.trusted_peers: dict[str, str] = dict(trusted_peers or {})
        self._crypto_lock = threading.Lock()

        self.peers: dict[str, dict[str, Any]] = {}
        self.peer_lock = threading.Lock()
        self.running = False
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._threads: list[threading.Thread] = []
        self._dnssd_proc: subprocess.Popen[bytes] | None = None

        # Live aiortc state (for headless CLI calls & selftest)
        self.pcs: list[RTCPeerConnection] = []
        self.rx_metrics: AudioReceiverMetrics = AudioReceiverMetrics()
        self._rx_tasks: list[asyncio.Task[Any]] = []

        # Browser UI handoff state
        self.last_browser_poll = 0.0
        self.pending_browser_offer: dict[str, Any] | None = None
        self.answer_waiters: dict[str, asyncio.Future[dict[str, Any] | None]] = {}

    def _cors_headers(self) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
        }

    def _self_info(self) -> dict[str, Any]:
        return {
            "peer_id": self.peer_id,
            "pubkey_b64": self.pub_b64,
            "name": self.name,
            "ip": self.bind_ip,
            "port": self.port,
            "scheme": self.scheme,
        }

    def sign_envelope(self, call_id: str, sdp: str, msg_type: str = "offer") -> dict[str, Any]:
        fp = extract_dtls_fingerprint(sdp)
        nonce = secrets.token_urlsafe(16)
        ts = int(time.time())
        msg = canonical_payload(call_id, self.peer_id, self.pub_b64, fp, nonce, ts)
        sig_b64 = base64.b64encode(self.priv_key.sign(msg)).decode("ascii")
        return {
            "type": msg_type,
            "call_id": call_id,
            "peer_id": self.peer_id,
            "from_peer_id": self.peer_id,
            "name": self.name,
            "from_name": self.name,
            "pubkey_b64": self.pub_b64,
            "dtls_fingerprint": fp,
            "nonce": nonce,
            "ts": ts,
            "signature_b64": sig_b64,
            "sdp": sdp,
            "ice_mode": "host-only-offline",
        }

    def verify_envelope(self, body: dict[str, Any]) -> tuple[bool, str]:
        required = ("call_id", "peer_id", "pubkey_b64", "dtls_fingerprint", "nonce", "ts", "signature_b64", "sdp")
        if any(not body.get(k) for k in required):
            return False, "MISSING_OR_INVALID_SIGNATURE"
        try:
            now = int(time.time())
            ts = int(body["ts"])
            if abs(now - ts) > MAX_CLOCK_SKEW_SECONDS:
                return False, "STALE_TIMESTAMP"
            nonce = str(body["nonce"])
            with self._crypto_lock:
                # Prune expired nonces
                cutoff = now - NONCE_TTL_SECONDS
                stale = [k for k, v in self.seen_nonces.items() if v < cutoff]
                for k in stale:
                    self.seen_nonces.pop(k, None)
                if nonce in self.seen_nonces:
                    return False, "NONCE_REPLAY"

            pub_b64 = str(body["pubkey_b64"])
            peer_id = str(body["peer_id"])
            if peer_id_from_pub(pub_b64) != peer_id:
                return False, "PEER_ID_PUBKEY_MISMATCH"
            sdp_fp = extract_dtls_fingerprint(str(body["sdp"]))
            if sdp_fp != str(body["dtls_fingerprint"]).upper():
                return False, "DTLS_FINGERPRINT_MISMATCH"

            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64, validate=True))
            msg = canonical_payload(str(body["call_id"]), peer_id, pub_b64, sdp_fp, nonce, ts)
            pub.verify(base64.b64decode(str(body["signature_b64"]), validate=True), msg)

            with self._crypto_lock:
                if peer_id in self.trusted_peers and self.trusted_peers[peer_id] != pub_b64:
                    return False, "KEY_MISMATCH"
                if self.require_paired and peer_id not in self.trusted_peers:
                    return False, "UNPAIRED_PEER"
                self.seen_nonces[nonce] = now
        except (InvalidSignature, ValueError, KeyError, TypeError):
            return False, "MISSING_OR_INVALID_SIGNATURE"
        return True, "OK"

    def _verify_beacon(self, msg: dict[str, Any]) -> bool:
        if msg.get("proto") != BEACON_PROTO:
            return False
        required = ("peer_id", "name", "ip", "port", "scheme", "pubkey_b64", "ts", "signature_b64")
        if any(msg.get(k) in (None, "") for k in required):
            return False
        try:
            now = int(time.time())
            ts = int(msg["ts"])
            if abs(now - ts) > MAX_CLOCK_SKEW_SECONDS:
                return False
            pub_b64 = str(msg["pubkey_b64"])
            peer_id = str(msg["peer_id"])
            if peer_id_from_pub(pub_b64) != peer_id:
                return False
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64, validate=True))
            payload = canonical_beacon(
                peer_id,
                str(msg["name"]),
                str(msg["ip"]),
                int(msg["port"]),
                str(msg["scheme"]),
                pub_b64,
                ts,
            )
            pub.verify(base64.b64decode(str(msg["signature_b64"]), validate=True), payload)
            return True
        except (InvalidSignature, ValueError, KeyError, TypeError):
            return False

    def pair_peer(self, peer_id: str, pubkey_b64: str) -> None:
        if peer_id_from_pub(pubkey_b64) != peer_id:
            raise ValueError("peer_id does not match sha256(pubkey_b64)[:16]")
        with self._crypto_lock:
            self.trusted_peers[peer_id] = pubkey_b64

    def _attach_rx_consumer(self, pc: RTCPeerConnection, metrics: AudioReceiverMetrics) -> None:
        @pc.on("track")
        def _on_track(track: MediaStreamTrack) -> None:
            if track.kind != "audio":
                return

            async def _pump() -> None:
                try:
                    while True:
                        frame = await track.recv()
                        metrics.record_frame(frame)
                except (MediaStreamError, asyncio.CancelledError):
                    pass
                except Exception as exc:  # pragma: no cover
                    print(f"[WARN] rx consumer error: {exc}", file=sys.stderr)

            self._rx_tasks.append(asyncio.create_task(_pump()))

    async def _handle_options(self, _request: web.Request) -> web.Response:
        return web.Response(status=204, headers=self._cors_headers())

    async def _handle_favicon(self, _request: web.Request) -> web.Response:
        return web.Response(status=204)

    async def _handle_index(self, _request: web.Request) -> web.Response:
        return web.Response(text=build_offline_html(self._self_info()), content_type="text/html")

    async def _handle_peers(self, request: web.Request) -> web.Response:
        if request.query.get("browser") == "1":
            self.last_browser_poll = time.monotonic()
        with self.peer_lock:
            now = time.time()
            peers = [p for p in self.peers.values() if now - p.get("last_seen", now) < 6.0]
        return web.json_response({"self": self._self_info(), "peers": peers}, headers=self._cors_headers())

    async def _handle_qr_card(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": self.name,
                "peer_id": self.peer_id,
                "pubkey_b64": self.pub_b64,
                "pubkey_sha256": self.peer_id,
                "pairing_uri": build_pairing_uri(
                    self.peer_id, self.pub_b64, self.name, self.bind_ip, self.port, self.scheme
                ),
                "endpoints": [f"{self.scheme}://{self.bind_ip}:{self.port}"],
                "require_paired": self.require_paired,
                "mode": "offline-lan-ed25519-dtls-srtp",
            },
            headers=self._cors_headers(),
        )

    async def _handle_pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        pid = str(body.get("peer_id") or "").strip()
        pub = str(body.get("pubkey_b64") or "").strip()
        try:
            self.pair_peer(pid, pub)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=self._cors_headers())
        return web.json_response({"ok": True, "peer_id": pid}, headers=self._cors_headers())

    async def _handle_sign_envelope(self, request: web.Request) -> web.Response:
        body = await request.json()
        call_id = str(body.get("call_id") or f"lan-{uuid.uuid4().hex[:8]}")
        sdp = str(body.get("sdp") or "")
        msg_type = str(body.get("type") or "offer")
        try:
            env = self.sign_envelope(call_id, sdp, msg_type=msg_type)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400, headers=self._cors_headers())
        return web.json_response(env, headers=self._cors_headers())

    async def _handle_verify_envelope(self, request: web.Request) -> web.Response:
        body = await request.json()
        ok, code = self.verify_envelope(body)
        if not ok:
            return web.json_response({"ok": False, "error": code}, status=403, headers=self._cors_headers())
        return web.json_response({"ok": True, "code": code}, headers=self._cors_headers())

    async def _handle_metrics(self, _request: web.Request) -> web.Response:
        if not self.pcs:
            return web.json_response({"active": False}, headers=self._cors_headers())
        m = await extract_pc_metrics(self.pcs[-1], self.rx_metrics)
        return web.json_response({"active": True, **m}, headers=self._cors_headers())

    async def _handle_incoming(self, _request: web.Request) -> web.Response:
        self.last_browser_poll = time.monotonic()
        return web.json_response({"offer": self.pending_browser_offer}, headers=self._cors_headers())

    async def _handle_browser_answer(self, request: web.Request) -> web.Response:
        body = await request.json()
        cid = str(body.get("call_id") or "")
        fut = self.answer_waiters.pop(cid, None)
        self.pending_browser_offer = None
        if fut and not fut.done():
            fut.set_result(body)
        return web.json_response({"ok": True}, headers=self._cors_headers())

    async def _handle_browser_reject(self, request: web.Request) -> web.Response:
        body = await request.json()
        cid = str(body.get("call_id") or "")
        fut = self.answer_waiters.pop(cid, None)
        self.pending_browser_offer = None
        if fut and not fut.done():
            fut.set_result(None)
        return web.json_response({"ok": True}, headers=self._cors_headers())

    async def _handle_signal_offer(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "INVALID_JSON"}, status=400, headers=self._cors_headers())

        # Mandatory Ed25519 + DTLS fingerprint + nonce replay + freshness check (DEF-12)
        ok, code = self.verify_envelope(body)
        if not ok:
            print(f"[SECURITY] Rejected LAN offer: {code}", flush=True)
            return web.json_response({"error": code}, status=403, headers=self._cors_headers())

        call_id = str(body["call_id"])
        force_aiortc = request.query.get("target") == "aiortc"

        browser_active = (not force_aiortc) and ((time.monotonic() - self.last_browser_poll) < 3.0)
        if browser_active:
            fut: asyncio.Future[dict[str, Any] | None] = asyncio.get_running_loop().create_future()
            self.answer_waiters[call_id] = fut
            self.pending_browser_offer = body
            try:
                ans = await asyncio.wait_for(fut, timeout=25.0)
            except asyncio.TimeoutError:
                self.answer_waiters.pop(call_id, None)
                self.pending_browser_offer = None
                return web.json_response({"error": "answer_timeout"}, status=408, headers=self._cors_headers())
            if ans is None:
                return web.json_response({"error": "rejected"}, status=486, headers=self._cors_headers())
            return web.json_response(ans, headers=self._cors_headers())

        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        self.pcs.append(pc)
        self._attach_rx_consumer(pc, self.rx_metrics)
        pc.addTrack(ToneAudioTrack(freq_hz=self.freq_hz))

        offer = RTCSessionDescription(sdp=str(body["sdp"]), type="offer")
        await pc.setRemoteDescription(offer)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await wait_ice_gathering_complete(pc)

        signed_ans = self.sign_envelope(call_id, pc.localDescription.sdp, msg_type="answer")
        return web.json_response(signed_ans, headers=self._cors_headers())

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
                if not self._verify_beacon(msg):
                    continue
                with self.peer_lock:
                    self.peers[msg["peer_id"]] = {**msg, "last_seen": time.time()}
        finally:
            sock.close()

    def _announce_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        try:
            while self.running:
                ts = int(time.time())
                payload = canonical_beacon(
                    self.peer_id, self.name, self.bind_ip, self.port, self.scheme, self.pub_b64, ts
                )
                sig_b64 = base64.b64encode(self.priv_key.sign(payload)).decode("ascii")
                beacon = {
                    "proto": BEACON_PROTO,
                    "peer_id": self.peer_id,
                    "name": self.name,
                    "ip": self.bind_ip,
                    "port": self.port,
                    "scheme": self.scheme,
                    "pubkey_b64": self.pub_b64,
                    "ts": ts,
                    "signature_b64": sig_b64,
                }
                try:
                    sock.sendto(json.dumps(beacon).encode("utf-8"), (self.mcast_grp, self.mcast_port))
                except OSError:
                    pass
                time.sleep(0.5)
        finally:
            sock.close()

    def _start_dnssd_if_available(self) -> None:
        if self.bind_ip == "127.0.0.1":
            return
        dnssd = shutil.which("dns-sd")
        if not dnssd:
            return
        try:
            self._dnssd_proc = subprocess.Popen(
                [
                    dnssd,
                    "-R",
                    self.name,
                    "_callhelper._tcp",
                    "local",
                    str(self.port),
                    f"peer_id={self.peer_id}",
                    f"pubkey={self.pub_b64}",
                    f"scheme={self.scheme}",
                    f"ip={self.bind_ip}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._dnssd_proc = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/favicon.ico", self._handle_favicon)
        app.router.add_get("/peers", self._handle_peers)
        app.router.add_get("/api/peers", self._handle_peers)
        app.router.add_get("/qr-card", self._handle_qr_card)
        app.router.add_get("/api/metrics", self._handle_metrics)
        app.router.add_get("/api/incoming", self._handle_incoming)
        app.router.add_post("/api/pair", self._handle_pair)
        app.router.add_post("/api/sign-envelope", self._handle_sign_envelope)
        app.router.add_post("/api/verify-envelope", self._handle_verify_envelope)
        app.router.add_post("/api/answer", self._handle_browser_answer)
        app.router.add_post("/api/reject", self._handle_browser_reject)
        app.router.add_post("/signal/offer", self._handle_signal_offer)
        for route in ("/signal/offer", "/peers", "/qr-card", "/api/pair", "/api/metrics"):
            app.router.add_route("OPTIONS", route, self._handle_options)

        ssl_ctx: ssl.SSLContext | None = None
        if self.use_tls:
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(str(self.cert_file), str(self.key_file))

        listen_host = "127.0.0.1" if self.bind_ip == "127.0.0.1" else "0.0.0.0"
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, listen_host, self.port, ssl_context=ssl_ctx)
        await self._site.start()
        if self.port == 0 and self._site._server is not None:
            self.port = self._site._server.sockets[0].getsockname()[1]

        self._start_dnssd_if_available()
        self.running = True
        for target in (self._listen_multicast, self._announce_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    async def stop(self) -> None:
        self.running = False
        if self._dnssd_proc is not None:
            try:
                self._dnssd_proc.terminate()
                self._dnssd_proc.wait(timeout=2)
            except Exception:
                self._dnssd_proc.kill()
            self._dnssd_proc = None
        for task in self._rx_tasks:
            task.cancel()
        for pc in self.pcs:
            await pc.close()
        self.pcs.clear()
        if self._runner:
            await self._runner.cleanup()

    async def call_peer(
        self, target_peer: dict[str, Any], connect_host: str | None = None
    ) -> tuple[RTCPeerConnection, AudioReceiverMetrics, float, dict[str, Any]]:
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        self.pcs.append(pc)
        rx = AudioReceiverMetrics()
        self._attach_rx_consumer(pc, rx)
        pc.addTrack(ToneAudioTrack(freq_hz=self.freq_hz))

        t0 = time.perf_counter()
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await wait_ice_gathering_complete(pc)

        call_id = f"lan-{secrets.token_hex(6)}"
        signed_offer = self.sign_envelope(call_id, pc.localDescription.sdp, msg_type="offer")

        scheme = target_peer.get("scheme", self.scheme)
        host = connect_host or target_peer["ip"]
        url = f"{scheme}://{host}:{target_peer['port']}/signal/offer"
        ssl_ctx = build_client_ssl_context(self.ca_file) if scheme == "https" else None
        connector = TCPConnector(ssl=ssl_ctx) if ssl_ctx is not None else None
        async with ClientSession(connector=connector) as session:
            async with session.post(url, json=signed_offer) as resp:
                resp.raise_for_status()
                ans = await resp.json()

        ok, code = self.verify_envelope(ans)
        if not ok:
            raise RuntimeError(f"Rejected untrusted peer answer: {code}")

        await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type="answer"))
        while pc.iceConnectionState not in ("connected", "completed") and time.perf_counter() - t0 < 10.0:
            await asyncio.sleep(0.05)
        connect_ms = (time.perf_counter() - t0) * 1000.0
        return pc, rx, connect_ms, signed_offer


async def run_selftest() -> int:
    print("=== Gate 6 Authenticated Offline LAN Self-Test (Real mkcert TLS + Ed25519 + Attacks) ===")
    alice = OfflineLanNode("alice-lan", port=0, bind_ip="127.0.0.1", use_tls=True, mcast_port=45460, freq_hz=440.0)
    bob = OfflineLanNode("bob-lan", port=0, bind_ip="127.0.0.1", use_tls=True, mcast_port=45460, freq_hz=520.0)
    bob_paired = OfflineLanNode(
        "bob-paired", port=0, bind_ip="127.0.0.1", use_tls=True, mcast_port=45461, require_paired=True
    )
    await alice.start()
    await bob.start()
    await bob_paired.start()
    try:
        t0 = time.perf_counter()
        discovered = None
        while time.perf_counter() - t0 < 5.0:
            with alice.peer_lock:
                if bob.peer_id in alice.peers:
                    discovered = alice.peers[bob.peer_id]
                    break
            await asyncio.sleep(0.05)
        if not discovered:
            print("[FAIL] Signed UDP multicast discovery timed out")
            return 1
        disc_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[PASS] Signed UDP multicast discovery: alice found {discovered['name']} ({discovered['peer_id']}) in {disc_ms:.1f} ms")

        # Use hostname "localhost" so mkcert TLS certificate SAN verifies strictly (DEF-11)
        pc_a, rx_a, connect_ms, accepted_offer = await alice.call_peer(discovered, connect_host="localhost")
        await asyncio.sleep(3.2)
        pc_b = bob.pcs[-1]
        metrics_a = await extract_pc_metrics(pc_a, rx_a)
        metrics_b = await extract_pc_metrics(pc_b, bob.rx_metrics)

        print(f"[INFO] Real-TLS ICE/DTLS connect time: {connect_ms:.1f} ms")
        print(f"[INFO] Alice metrics: {json.dumps(metrics_a)}")
        print(f"[INFO] Bob   metrics: {json.dumps(metrics_b)}")

        # --- Security Attack Matrix (6/6 MUST return HTTP 403) ---
        ssl_ctx = build_client_ssl_context()
        bob_url = f"https://localhost:{bob.port}/signal/offer"
        bob_paired_url = f"https://localhost:{bob_paired.port}/signal/offer"
        attack_results: dict[str, int] = {}

        async with ClientSession(connector=TCPConnector(ssl=ssl_ctx)) as session:
            # 1. Unsigned offer
            async with session.post(bob_url, json={"call_id": "atk-1", "peer_id": "spoof", "sdp": accepted_offer["sdp"]}) as r:
                attack_results["unsigned_offer"] = r.status
            # 2. Forged peer_id with valid Alice key/sig
            forged = dict(accepted_offer, peer_id="spoofed-ceo-0000", nonce=secrets.token_urlsafe(16))
            async with session.post(bob_url, json=forged) as r:
                attack_results["forged_peer_id"] = r.status
            # 3. MITM DTLS fingerprint tamper
            tampered_sdp = re.sub(
                r"(a=fingerprint:sha-256\s+)[0-9A-Fa-f]{2}",
                lambda m: m.group(1) + ("00" if m.group(0)[-2:].upper() != "00" else "FF"),
                accepted_offer["sdp"],
                count=1,
            )
            mitm = dict(accepted_offer, sdp=tampered_sdp, nonce=secrets.token_urlsafe(16))
            async with session.post(bob_url, json=mitm) as r:
                attack_results["mitm_dtls_tamper"] = r.status
            # 4. Nonce replay of exact previously accepted offer
            async with session.post(bob_url, json=accepted_offer) as r:
                attack_results["nonce_replay"] = r.status
            # 5. Stale timestamp (>30s old)
            stale_fp = extract_dtls_fingerprint(accepted_offer["sdp"])
            stale_nonce = secrets.token_urlsafe(16)
            stale_ts = int(time.time()) - 120
            stale_msg = canonical_payload("atk-stale", alice.peer_id, alice.pub_b64, stale_fp, stale_nonce, stale_ts)
            stale_env = {
                **accepted_offer,
                "call_id": "atk-stale",
                "nonce": stale_nonce,
                "ts": stale_ts,
                "signature_b64": base64.b64encode(alice.priv_key.sign(stale_msg)).decode("ascii"),
            }
            async with session.post(bob_url, json=stale_env) as r:
                attack_results["stale_timestamp"] = r.status
            # 6. Unpaired peer rejected when require_paired=True
            unpaired_env = alice.sign_envelope("atk-unpaired", accepted_offer["sdp"])
            async with session.post(bob_paired_url, json=unpaired_env) as r:
                attack_results["unpaired_peer"] = r.status

        checks = {
            "alice_ice_connected": metrics_a["iceConnectionState"] in ("connected", "completed"),
            "bob_ice_connected": metrics_b["iceConnectionState"] in ("connected", "completed"),
            "alice_dtls_connected": metrics_a["dtlsState"] == "connected",
            "bob_dtls_connected": metrics_b["dtlsState"] == "connected",
            "alice_tx_gt_50": metrics_a["packetsSent"] > 50,
            "alice_rx_gt_50": metrics_a["packetsReceived"] > 50,
            "bob_tx_gt_50": metrics_b["packetsSent"] > 50,
            "bob_rx_gt_50": metrics_b["packetsReceived"] > 50,
            "alice_nonzero_rms": metrics_a["nonzeroRmsFrames"] > 20 and metrics_a["peakRms"] > 100.0,
            "bob_nonzero_rms": metrics_b["nonzeroRmsFrames"] > 20 and metrics_b["peakRms"] > 100.0,
            **{f"attack_403_{k}": v == 403 for k, v in attack_results.items()},
        }
        print(f"[INFO] Attack status codes: {json.dumps(attack_results)}")
        all_ok = all(checks.values())
        for k, v in checks.items():
            print(f"[{'PASS' if v else 'FAIL'}] {k}")
        return 0 if all_ok else 1
    finally:
        await alice.stop()
        await bob.stop()
        await bob_paired.stop()


async def run_server(args: argparse.Namespace) -> None:
    trusted: dict[str, str] = {}
    for item in args.pair_peer or []:
        if ":" not in item:
            raise ValueError(f"Invalid --pair-peer format (expected peer_id:pubkey_b64): {item}")
        pid, pub = item.split(":", 1)
        trusted[pid.strip()] = pub.strip()
    node = OfflineLanNode(
        name=args.name,
        port=args.port,
        bind_ip=args.bind_ip,
        use_tls=not args.no_tls,
        mcast_port=args.mcast_port,
        require_paired=args.require_paired,
        trusted_peers=trusted,
    )
    await node.start()
    print(f"Offline LAN node '{node.name}' (id={node.peer_id}) listening at {node.scheme}://{node.bind_ip}:{node.port}", flush=True)
    print(f"PUBKEY_B64={node.pub_b64}", flush=True)
    print(f"Broadcasting signed UDP multicast ({BEACON_PROTO}) on {MCAST_GRP}:{args.mcast_port} + mDNS _callhelper._tcp.", flush=True)
    try:
        while True:
            await asyncio.sleep(5)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await node.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper Gate 6 Authenticated Offline LAN P2P Audio Node")
    parser.add_argument("--name", default="lan-node")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bind-ip", default=None)
    parser.add_argument("--mcast-port", type=int, default=MCAST_PORT)
    parser.add_argument("--no-tls", action="store_true", help="Disable HTTPS (loopback CLI debugging only)")
    parser.add_argument("--require-paired", action="store_true", help="Reject offers from unpaired peers")
    parser.add_argument("--pair-peer", action="append", help="Pre-pair trusted peer as peer_id:pubkey_b64")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return asyncio.run(run_selftest())
    try:
        asyncio.run(run_server(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
