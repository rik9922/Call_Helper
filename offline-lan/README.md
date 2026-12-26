# Offline Local Wi-Fi Calling Prototype (Zero-Internet Mode)

Inspired by **Meshenger's serverless LAN architecture**, this prototype enables two **SIM-less, Wi-Fi-only devices** connected to the same Wi-Fi router (even with the WAN/internet cable unplugged) to discover each other and exchange encrypted WebRTC SDP offers/answers **with zero central server, zero STUN, and zero TURN**.

## How It Works

1. **Discovery (Tier 1A — automatic LAN multicast):** Peers send lightweight JSON beacons every `600 ms` on link-local UDP multicast `239.255.42.99:45454` (TTL=1, stays on the same Wi-Fi router).
2. **Identity / Out-of-Band Pairing (Tier 1B — Meshenger-style QR card):** Each peer exposes `GET /qr-card` containing `{ name, peer_id (SHA-256 fingerprint), endpoints }` so contacts can be paired directly without phone numbers or directories.
3. **Direct P2P Signaling:** The caller sends a WebRTC SDP offer (`typ host` candidates only, Opus 48 kHz, DTLS-SRTP) directly over HTTP/TCP to `http://<peer-ip>:<port>/signal/offer`, and the callee responds directly with its SDP answer.
4. **Media:** Once integrated into native WebRTC (`react-native-webrtc` / browser `RTCPeerConnection`), DTLS-SRTP encrypted Opus media flows directly device-to-device over the router with ~1–5 ms latency.

## Run Locally

```bash
# Automated 2-peer self-test (no internet, no Docker required)
python3 offline-lan/lan_peer.py --selftest

# Live mode on two devices sharing an offline Wi-Fi router
python3 offline-lan/lan_peer.py --name alice --port 8765
python3 offline-lan/lan_peer.py --name bob --port 8766
```

## Production Hardening Notes
- Pair with **IPv6 link-local addresses (`fe80::/10`)** and **mDNS (`_callhelper._tcp.local`)** for DHCP-less hotspot/ad-hoc networks.
- Sign/encrypt the JSON offer/answer envelope using each peer's paired **Ed25519 / X25519** keypair (preventing LAN spoofing).
- Note that some public/guest Wi-Fi routers enable **AP client isolation**, which blocks direct peer-to-peer packets — fall back automatically to Tier 2 (`ROUTE_FREE_IP` via central signaling/TURN) when isolation is detected.
