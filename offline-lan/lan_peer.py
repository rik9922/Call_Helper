#!/usr/bin/env python3
"""
Call_Helper Phase 5A — Real Offline Local Wi-Fi (Zero-Internet) P2P WebRTC Audio Node.

Inspired by Meshenger's serverless LAN architecture:
  - Zero internet, zero Kamailio, zero Asterisk, zero external STUN/TURN servers.
  - Peer discovery via UDP multicast (239.255.42.99:45454, TTL=1).
  - Direct peer-to-peer SDP Offer/Answer signaling over local HTTPS (mkcert) or HTTP (--no-tls).
  - Real DTLS-SRTP encrypted Opus audio via aiortc (host-candidate-only LAN ICE).
  - Self-contained zero-CDN light-theme browser UI served at GET /.

Modes:
  1. Headless CLI selftest (2 real aiortc peers exchanging 440 Hz Opus over DTLS-SRTP):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --selftest
  2. Live HTTPS node (auto-uses infra/certs/localhost+lan*.pem):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --name alice --port 8765
  3. Debug HTTP node (loopback CLI only):
       offline-lan/.venv/bin/python offline-lan/lan_peer.py --name bob --port 8766 --no-tls
"""

from __future__ import annotations

import argparse
import asyncio
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import secrets
import socket
import ssl
import struct
import sys
import threading
import time
from typing import Any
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

MCAST_GRP = "239.255.42.99"
MCAST_PORT = 45454
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = 960  # 20 ms @ 48 kHz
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

    # Fall back to negotiated audio codec from remote/local SDP if getStats() omits codec report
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
    """Zero-CDN, 100% self-contained light-theme WebRTC UI for offline LAN calling."""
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
<title>Call_Helper Offline LAN — {name}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%232563eb'/%3E%3C/svg%3E" />
<style>
  :root {{ --bg:#f8fafc; --card:#fff; --border:#e2e8f0; --fg:#0f172a; --muted:#64748b; --blue:#2563eb; --green:#059669; --red:#dc2626; --amber:#b45309; }}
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
      <h1 class="title">Call_Helper · Offline LAN P2P</h1>
      <p class="sub">Zero-Internet Mode · No STUN/TURN · No Server · Direct DTLS-SRTP Opus</p>
    </div>
    <span class="badge">OFFLINE-READY · ₹0</span>
  </div>

  <div class="card grid" style="margin-top:0">
    <div class="stat"><div class="stat-k">Display Name</div><div class="stat-v" id="self-name">{name}</div></div>
    <div class="stat"><div class="stat-k">SIM-less Peer ID</div><div class="stat-v mono" id="self-id">{peer_id}</div></div>
    <div class="stat"><div class="stat-k">Local Endpoint</div><div class="stat-v mono">{scheme}://{ip}:{port}</div></div>
    <div class="stat"><div class="stat-k">ICE Mode</div><div class="stat-v">Host-Only LAN</div></div>
  </div>

  <div class="card">
    <div class="row">
      <h2 class="title" style="font-size:15px">Discovered Peers on Same Wi-Fi</h2>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <span class="sub" id="status-text">Scanning UDP multicast 239.255.42.99…</span>
        <button class="btn-call" id="btn-call-local-aiortc" data-testid="call-local-aiortc">Call Local AIORTC Node</button>
      </div>
    </div>
    <div class="peers" id="peers-list">
      <p class="sub">Waiting for nearby LAN peers…</p>
    </div>
  </div>

  <div class="card">
    <div class="row">
      <h2 class="title" style="font-size:15px">Direct WebRTC Call</h2>
      <span class="mono" id="call-phase">IDLE</span>
    </div>

    <div id="incoming-box" class="incoming hidden" style="margin-top:12px">
      <div>
        <div class="stat-k" style="color:#1d4ed8">Incoming Direct LAN Call</div>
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

  async function callPeer(peer, forceAiortc = false) {{
    setPhase("OUTGOING", peer.name);
    const peerConn = await buildPeerConn(peer.name);
    const offer = await peerConn.createOffer();
    await peerConn.setLocalDescription(offer);
    await waitIce(peerConn);

    const qs = forceAiortc ? "?target=aiortc" : "";
    const url = `${{peer.scheme || selfInfo.scheme}}://${{peer.ip}}:${{peer.port}}/signal/offer${{qs}}`;
    const res = await fetch(url, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{
        type: "offer",
        call_id: "lan-" + Math.random().toString(16).slice(2, 10),
        from_peer_id: selfInfo.peer_id,
        from_name: selfInfo.name,
        sdp: peerConn.localDescription.sdp,
      }}),
    }});
    if (!res.ok) {{
      document.getElementById("status-text").textContent = "Call rejected/failed (" + res.status + ")";
      cleanupCall();
      return;
    }}
    const ans = await res.json();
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
    const peerConn = await buildPeerConn(offer.from_name);
    await peerConn.setRemoteDescription(new RTCSessionDescription({{ type: "offer", sdp: offer.sdp }}));
    const answer = await peerConn.createAnswer();
    await peerConn.setLocalDescription(answer);
    await waitIce(peerConn);
    await fetch("/api/answer", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ call_id: offer.call_id, sdp: peerConn.localDescription.sdp }}),
    }});
    pendingOffer = null;
    setPhase("ESTABLISHED", offer.from_name);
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
        p.textContent = "Waiting for nearby LAN peers…";
        list.appendChild(p);
      }} else {{
        document.getElementById("status-text").textContent = state.discoveredPeers.length + " peer(s) online on LAN";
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
          setPhase("INCOMING", iData.offer.from_name);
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
        mcast_grp: str = MCAST_GRP,
        mcast_port: int = MCAST_PORT,
        freq_hz: float = 440.0,
    ) -> None:
        self.name = name
        self.bind_ip = bind_ip or get_lan_ip()
        self.port = port
        self.use_tls = use_tls
        self.scheme = "https" if use_tls else "http"
        self.cert_file = cert_file
        self.key_file = key_file
        self.mcast_grp = mcast_grp
        self.mcast_port = mcast_port
        self.freq_hz = freq_hz

        self.pubkey_material = secrets.token_hex(32)
        self.peer_id = hashlib.sha256(self.pubkey_material.encode("utf-8")).hexdigest()[:16]
        self.peers: dict[str, dict[str, Any]] = {}
        self.peer_lock = threading.Lock()
        self.running = False
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._threads: list[threading.Thread] = []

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
            "name": self.name,
            "ip": self.bind_ip,
            "port": self.port,
            "scheme": self.scheme,
        }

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
                "pubkey_sha256": self.peer_id,
                "endpoints": [f"{self.scheme}://{self.bind_ip}:{self.port}"],
                "mode": "offline-lan-dtls-srtp-host-only",
            },
            headers=self._cors_headers(),
        )

    async def _handle_incoming(self, _request: web.Request) -> web.Response:
        self.last_browser_poll = time.monotonic()
        return web.json_response({"offer": self.pending_browser_offer}, headers=self._cors_headers())

    async def _handle_browser_answer(self, request: web.Request) -> web.Response:
        body = await request.json()
        cid = body.get("call_id", "")
        fut = self.answer_waiters.pop(cid, None)
        self.pending_browser_offer = None
        if fut and not fut.done():
            fut.set_result({"type": "answer", "call_id": cid, "from_peer_id": self.peer_id, "from_name": self.name, "sdp": body["sdp"]})
        return web.json_response({"ok": True}, headers=self._cors_headers())

    async def _handle_browser_reject(self, request: web.Request) -> web.Response:
        body = await request.json()
        cid = body.get("call_id", "")
        fut = self.answer_waiters.pop(cid, None)
        self.pending_browser_offer = None
        if fut and not fut.done():
            fut.set_result(None)
        return web.json_response({"ok": True}, headers=self._cors_headers())

    async def _handle_signal_offer(self, request: web.Request) -> web.Response:
        body = await request.json()
        call_id = body.get("call_id") or f"lan-{uuid.uuid4().hex[:8]}"
        force_aiortc = request.query.get("target") == "aiortc"

        # If a browser UI tab is actively open on this node, hand off to the user to Answer!
        browser_active = (not force_aiortc) and ((time.monotonic() - self.last_browser_poll) < 3.0)
        if browser_active:
            fut: asyncio.Future[dict[str, Any] | None] = asyncio.get_running_loop().create_future()
            self.answer_waiters[call_id] = fut
            self.pending_browser_offer = {**body, "call_id": call_id}
            try:
                ans = await asyncio.wait_for(fut, timeout=25.0)
            except asyncio.TimeoutError:
                self.answer_waiters.pop(call_id, None)
                self.pending_browser_offer = None
                return web.json_response({"error": "answer_timeout"}, status=408, headers=self._cors_headers())
            if ans is None:
                return web.json_response({"error": "rejected"}, status=486, headers=self._cors_headers())
            return web.json_response(ans, headers=self._cors_headers())

        # Otherwise answer directly in headless Python using real aiortc DTLS-SRTP + 440 Hz Opus!
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        self.pcs.append(pc)
        self._attach_rx_consumer(pc, self.rx_metrics)
        pc.addTrack(ToneAudioTrack(freq_hz=self.freq_hz))

        offer = RTCSessionDescription(sdp=body["sdp"], type="offer")
        await pc.setRemoteDescription(offer)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        await wait_ice_gathering_complete(pc)

        return web.json_response(
            {
                "type": "answer",
                "call_id": call_id,
                "from_peer_id": self.peer_id,
                "from_name": self.name,
                "sdp": pc.localDescription.sdp,
                "ice_mode": "host-only-offline",
            },
            headers=self._cors_headers(),
        )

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
                if msg.get("peer_id") == self.peer_id or msg.get("proto") != "callhelper-offline-lan-v2":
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
                beacon = {
                    "proto": "callhelper-offline-lan-v2",
                    "peer_id": self.peer_id,
                    "name": self.name,
                    "ip": self.bind_ip,
                    "port": self.port,
                    "scheme": self.scheme,
                }
                try:
                    sock.sendto(json.dumps(beacon).encode("utf-8"), (self.mcast_grp, self.mcast_port))
                except OSError:
                    pass
                time.sleep(0.5)
        finally:
            sock.close()

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/favicon.ico", self._handle_favicon)
        app.router.add_get("/peers", self._handle_peers)
        app.router.add_get("/api/peers", self._handle_peers)
        app.router.add_get("/qr-card", self._handle_qr_card)
        app.router.add_get("/api/incoming", self._handle_incoming)
        app.router.add_post("/api/answer", self._handle_browser_answer)
        app.router.add_post("/api/reject", self._handle_browser_reject)
        app.router.add_post("/signal/offer", self._handle_signal_offer)
        app.router.add_route("OPTIONS", "/signal/offer", self._handle_options)
        app.router.add_route("OPTIONS", "/peers", self._handle_options)
        app.router.add_route("OPTIONS", "/qr-card", self._handle_options)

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

        self.running = True
        for target in (self._listen_multicast, self._announce_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    async def stop(self) -> None:
        self.running = False
        for task in self._rx_tasks:
            task.cancel()
        for pc in self.pcs:
            await pc.close()
        self.pcs.clear()
        if self._runner:
            await self._runner.cleanup()

    async def call_peer(self, target_peer: dict[str, Any]) -> tuple[RTCPeerConnection, AudioReceiverMetrics, float]:
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        self.pcs.append(pc)
        rx = AudioReceiverMetrics()
        self._attach_rx_consumer(pc, rx)
        pc.addTrack(ToneAudioTrack(freq_hz=self.freq_hz))

        t0 = time.perf_counter()
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await wait_ice_gathering_complete(pc)

        scheme = target_peer.get("scheme", self.scheme)
        url = f"{scheme}://{target_peer['ip']}:{target_peer['port']}/signal/offer"
        connector = TCPConnector(ssl=False) if scheme == "https" else None
        async with ClientSession(connector=connector) as session:
            async with session.post(
                url,
                json={
                    "type": "offer",
                    "call_id": f"lan-{secrets.token_hex(6)}",
                    "from_peer_id": self.peer_id,
                    "from_name": self.name,
                    "sdp": pc.localDescription.sdp,
                },
            ) as resp:
                resp.raise_for_status()
                ans = await resp.json()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type="answer"))
        # Wait until ICE & DTLS both report connected
        while pc.iceConnectionState not in ("connected", "completed") and time.perf_counter() - t0 < 10.0:
            await asyncio.sleep(0.05)
        connect_ms = (time.perf_counter() - t0) * 1000.0
        return pc, rx, connect_ms


async def run_selftest() -> int:
    print("=== Offline LAN Real aiortc DTLS-SRTP Opus Self-Test (Zero Internet / No STUN/TURN) ===")
    alice = OfflineLanNode("alice-lan", port=0, bind_ip="127.0.0.1", use_tls=False, mcast_port=45460, freq_hz=440.0)
    bob = OfflineLanNode("bob-lan", port=0, bind_ip="127.0.0.1", use_tls=False, mcast_port=45460, freq_hz=440.0)
    await alice.start()
    await bob.start()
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
            print("[FAIL] UDP multicast discovery timed out")
            return 1
        disc_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[PASS] UDP multicast discovery: alice found {discovered['name']} ({discovered['peer_id']}) in {disc_ms:.1f} ms")

        pc_a, rx_a, connect_ms = await alice.call_peer(discovered)
        # Stream 440 Hz Opus bidirectionally for 3.5 seconds
        await asyncio.sleep(3.5)
        pc_b = bob.pcs[-1]
        metrics_a = await extract_pc_metrics(pc_a, rx_a)
        metrics_b = await extract_pc_metrics(pc_b, bob.rx_metrics)

        print(f"[INFO] ICE/DTLS connect time: {connect_ms:.1f} ms")
        print(f"[INFO] Alice metrics: {json.dumps(metrics_a)}")
        print(f"[INFO] Bob   metrics: {json.dumps(metrics_b)}")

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
        }
        all_ok = all(checks.values())
        for k, v in checks.items():
            print(f"[{'PASS' if v else 'FAIL'}] {k}")
        return 0 if all_ok else 1
    finally:
        await alice.stop()
        await bob.stop()


async def run_server(args: argparse.Namespace) -> None:
    node = OfflineLanNode(
        name=args.name,
        port=args.port,
        bind_ip=args.bind_ip,
        use_tls=not args.no_tls,
        mcast_port=args.mcast_port,
    )
    await node.start()
    print(f"Offline LAN node '{node.name}' (id={node.peer_id}) listening at {node.scheme}://{node.bind_ip}:{node.port}")
    print(f"Broadcasting UDP multicast discovery on {MCAST_GRP}:{args.mcast_port} (zero internet required). Ctrl+C to exit.")
    try:
        while True:
            await asyncio.sleep(5)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await node.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Call_Helper Offline LAN Real aiortc P2P Audio Node")
    parser.add_argument("--name", default="lan-node")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bind-ip", default=None)
    parser.add_argument("--mcast-port", type=int, default=MCAST_PORT)
    parser.add_argument("--no-tls", action="store_true", help="Disable HTTPS (loopback CLI debugging only)")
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
