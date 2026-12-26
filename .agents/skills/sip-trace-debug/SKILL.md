---
name: sip-trace-debug
description: >-
  Inspect Docker Compose telephony stack health, validate Kamailio and Asterisk
  PJSIP configs, capture SIP signaling via tshark or container logs, and
  diagnose SIP error codes (401, 403, 407, 488, NAT/media issues). Use when
  debugging SIP registration, call setup, audio failures, or signaling errors.
---

# SIP Trace & Debug Workflow

Follow these steps whenever diagnosing SIP registration, routing, SDP/ICE negotiation, or call failures in the local Call_Helper stack.

## 1. Check Stack Health & Logs

```bash
docker compose -f infra/docker-compose.yml ps
docker compose -f infra/docker-compose.yml logs --tail=100 kamailio asterisk coturn
```

Confirm all telephony containers are `Up` / `healthy` and note any restart loops, bind errors, or missing TLS cert errors.

## 2. Validate Configuration Syntax

- **Kamailio:**
  ```bash
  docker compose -f infra/docker-compose.yml exec kamailio kamailio -c -f /etc/kamailio/kamailio.cfg
  ```
- **Asterisk PJSIP & Dialplan:**
  ```bash
  docker compose -f infra/docker-compose.yml exec asterisk asterisk -rx "pjsip show endpoints"
  docker compose -f infra/docker-compose.yml exec asterisk asterisk -rx "pjsip show registrations"
  docker compose -f infra/docker-compose.yml exec asterisk asterisk -rx "dialplan show"
  ```
  Enable temporary SIP logging in Asterisk if needed:
  ```bash
  docker compose -f infra/docker-compose.yml exec asterisk asterisk -rx "pjsip set logger on"
  ```
  Remember to turn it back off when finished (`pjsip set logger off`).

## 3. Capture Live SIP Signaling

- **Live interactive view (terminal):**
  ```bash
  sngrep -d lo0 port 5060 or port 5061
  ```
- **Non-interactive capture with `tshark` (save to gitignored `.pcap`):**
  ```bash
  tshark -i lo0 -f "port 5060 or port 5061 or port 5066 or port 5067" -a duration:30 -w /tmp/call-debug.pcap
  tshark -r /tmp/call-debug.pcap -Y "sip" -T fields -e frame.time_relative -e ip.src -e ip.dst -e sip.Method -e sip.Status-Code -e sip.Call-ID
  ```
  Note: For encrypted WSS/TLS (`5061`/`443`), inspect plaintext inside Kamailio/Asterisk logs (`xlog`, `pjsip set logger on`) or WebRTC browser SIP.js console logs.

## 4. Diagnose Common SIP Error Codes & NAT Issues

| Code / Symptom | Likely Cause | Check |
| --- | --- | --- |
| `401 Unauthorized` / `407 Proxy Auth Required` | Normal first digest challenge OR wrong password/realm/HA1 | Confirm second `REGISTER`/`INVITE` includes `Authorization`/`Proxy-Authorization`; verify realm and `.env` test credentials match DB/Asterisk `auth` section. |
| `403 Forbidden` | Invalid domain, blocked IP, ACL mismatch, or auth user != From user | Check Kamailio auth/alias config, Asterisk `identify`/`endpoint` context, and source IP ACLs. |
| `488 Not Acceptable Here` | Codec, SRTP/DTLS, or SDP profile mismatch (e.g., `RTP/AVP` vs `UDP/TLS/RTP/SAVPF`) | Compare `INVITE` SDP offer vs endpoint `allow=` codecs (`opus`, `ulaw`), `webrtc=yes`, `dtls_auto_generate_cert`, and `media_encryption`. |
| One-way or no audio / NAT | Wrong `Contact`, `Record-Route`, or SDP `c=` / ICE candidate IP | Verify `external_media_address` / `external_signaling_address` (Asterisk), `rtpengine`/Coturn relay candidates, macOS Wi-Fi IP (`ipconfig getifaddr en0`), and Docker port mappings. |
| Call drops at ~30s | Missing `ACK` due to bad `Record-Route` / `Contact` URI | Trace `200 OK` -> `ACK` path and inspect `Contact` host/port/transport (`;transport=ws`). |

## 5. Verification Before Closing

Summarize:
1. Root cause backed by exact log/capture snippet (sanitized of secrets).
2. Config/code change made.
3. Re-run syntax check + live SIP call/registration confirmation showing `200 OK`.
