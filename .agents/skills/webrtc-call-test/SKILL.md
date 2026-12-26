---
name: webrtc-call-test
description: >-
  Verify local mkcert TLS certificates, launch two isolated Playwright browser
  tabs with fake media streams, place a WebRTC SIP call between two virtual
  numbers, and confirm ICE connected state plus active RTP audio statistics.
  Use when end-to-end testing the web-dialer WebRTC calling flow.
---

# WebRTC Call Test Workflow

Follow this procedure to prove two-way WebRTC calling works locally with ₹0 real hardware or PSTN.

## 1. Verify Local `mkcert` TLS Certificates

Check that certificates exist, include `localhost`, `127.0.0.1`, and the current Wi-Fi IP (`en0`), and are not expired:

```bash
ls -la infra/certs/
WIFI_IP=$(ipconfig getifaddr en0)
openssl x509 -in infra/certs/localhost+lan.pem -noout -dates -text | grep -A 1 -E "Not Before|Not After|Subject Alternative Name"
```

If the Wi-Fi IP changed since cert generation, regenerate certs in `infra/certs/` using `mkcert` and restart the TLS proxy/services.

## 2. Confirm Backend Services Are Reachable

Verify the web dialer (`https://localhost:<port>`), WSS signaling endpoint (`wss://localhost:<wss-port>`), and Coturn are running:

```bash
docker compose -f infra/docker-compose.yml ps
```

Ensure test credentials for two virtual numbers (Caller A and Callee B) are loaded from `.env` (never hardcoded).

## 3. Launch Two Isolated Browser Contexts with Fake Media

Configure Playwright / Chromium with two separate contexts (isolated cookies, storage, and SIP registrations) and fake audio/video devices so headless or automated tests produce real RTP packets:

- Chromium launch args:
  - `--use-fake-ui-for-media-stream`
  - `--use-fake-device-for-media-stream`
  - `--ignore-certificate-errors` (only as fallback if the browser doesn't load the macOS system root CA; prefer trusted `mkcert` CA)

Steps in the two isolated tabs:
1. Open the web dialer URL in **Context A** and register virtual number **A** (confirm `REGISTERED` status).
2. Open the web dialer URL in **Context B** and register virtual number **B** (confirm `REGISTERED` status).
3. Initiate a call from **A → B**.
4. Confirm incoming call UI rings in **B**, then click **Answer**.

## 4. Confirm ICE Connection & Active RTP Audio Stats

In **both** Context A and Context B, inspect `RTCPeerConnection.getStats()` (via SIP.js session description handler) and confirm:

- `iceConnectionState` is `connected` or `completed` (and `connectionState === 'connected'`).
- At least one `candidate-pair` with `state === 'succeeded'` and `nominated === true`.
- `outbound-rtp` (`kind === 'audio'`): `packetsSent` and `bytesSent` increase over a 3–5 second sample window.
- `inbound-rtp` (`kind === 'audio'`): `packetsReceived` and `bytesReceived` increase over the same window.

## 5. Clean Hangup & Evidence Report

1. Hang up from one side and verify both tabs return to `REGISTERED` / idle state with no stuck peer connections.
2. Check console logs for uncaught errors, TLS warnings, or ICE failures.
3. Report: tested URL, cert SANs verified, caller/callee virtual numbers (sanitized), selected ICE candidate pair type (`host`/`srflx`/`relay`), and `packetsSent`/`packetsReceived` deltas confirming live audio flow.
