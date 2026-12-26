# Call_Helper Lab Viability, Architecture & Unit-Economics Report

- **Date:** 2026-12-26
- **Track:** Architecture | Standards | Regulatory | Unit Economics
- **Status:** Verified (local ₹0 R&D lab on macOS Apple Silicon / OrbStack)

## Executive Summary

- **End-to-end ₹0 calling works today:** All 6 core containers (`postgres`, `kamailio`, `asterisk-core`, `asterisk-mock-carrier`, `coturn`, `control-api`) run natively on `linux/arm64`, serving both classic G.711 SIP (`verify_phase1_sip.py`: 4/4 PASS) and strict-TLS WebRTC Opus browsers (`webrtc-call-test.mjs`: 100% PASS, 0% loss, 1 ms RTT).
- **Opus cuts voice bandwidth nearly in half vs. G.711:** Live measurement showed **24.54–24.66 kbps payload (`~595.3 KB/min` bidirectional incl. IP/UDP/RTP overhead)** vs. **64.00 kbps payload (`1,171.9 KB/min` bidirectional)** for G.711 PCMU — a **1.97× efficiency gain**.
- **Seamless Wi-Fi resilience is viable:** Live `RTCPeerConnection.restartIce()` + SIP re-`INVITE` recovered connectivity and resumed **25+ new RTP packets (~500 ms of audio) in 992 ms total** without dropping the active call (`call_still_established: true`).
- **Zero-internet local LAN calling works:** The Meshenger-inspired prototype (`offline-lan/lan_peer.py`) achieved **105.1 ms** UDP multicast peer discovery and **6.7 ms** direct host-only SDP offer/answer exchange with zero STUN/TURN/internet.
- **"Free to users" math only works when most calls stay on Tier 1/2 (₹0):** Under India's post-2021 Bill-and-Keep (zero IUC) regime, app-to-PSTN calls still carry real UL-VNO interconnect, KYC, lawful-intercept (LI), and DID/carrier transit costs. Breakeven requires keeping **≥ 80–90% of minutes on Tier 1/2 IP**, pooling DIDs dynamically, and covering the residual Tier 3 fallback via B2B seats, opt-in ads, or capped monthly PSTN minutes.

---

## 1. Measured Lab Performance: Bandwidth & ICE Restart Recovery

### 1.1 Audio Bandwidth per Minute (Opus Measured vs. G.711 RFC 3551)

Opus figures below were **measured directly** from `RTCPeerConnection.getStats()` during an active `1001 → 1002` WebRTC call via `web-dialer/scripts/measure-viability.mjs` (5.0 s window, 251 TX / 250 RX packets, 0% loss, 1 ms RTT, strict `mkcert` TLS). G.711 PCMU values are exact **deterministic RFC 3551** calculations (160 B payload every 20 ms = 50 pkt/s).

| Metric | Opus (Measured, 20 ms frames) | G.711 PCMU (RFC 3551, 20 ms frames) | Ratio (G.711 / Opus) |
| --- | --- | --- | --- |
| Payload bitrate (one way, TX / RX) | **24.54 / 24.66 kbps** | 64.00 / 64.00 kbps | 2.60× |
| Payload volume per min (one way) | **179.7 / 180.6 KB/min** | 468.8 / 468.8 KB/min | 2.60× |
| Est. wire bitrate incl. 40 B IPv4+UDP+RTP | **40.61 / 40.66 kbps** | 80.00 / 80.00 kbps | 1.97× |
| **Bidirectional wire volume / min** | **595.3 KB/min (~0.58 MB/min)** | **1,171.9 KB/min (~1.14 MB/min)** | **1.97×** |
| Data per 60-min call (bidirectional) | **~34.9 MB** | **~68.7 MB** | 1.97× |

> *Note:* Real-world DTLS-SRTP adds a small fixed auth tag per packet (typically 10–16 bytes for GCM/HMAC), which slightly raises both codecs proportionally. Actual Opus bitrate adapts dynamically with voice activity (DTX/VBR).

### 1.2 ICE Restart & Wi-Fi Recovery Benchmark

Measured via `web-dialer/scripts/measure-viability.mjs` clicking **Restart ICE** mid-call on `1001 → 1002`:

| Measurement | Recorded Value |
| --- | --- |
| `ice_restart_count` | `1` |
| `ice_post_state` | `connected` |
| `ice_post_rtt_ms` | `1 ms` |
| `ice_restart_and_media_resume_ms` *(includes +25 new RTP packets ≈ 500 ms)* | **`992 ms`** |
| `call_still_established` | `true` |

On a real Wi-Fi handoff or Tailscale WireGuard tunnel switch, total audio interruption equals `STUN/ICE re-check + 1 SIP re-INVITE RTT` (~400–900 ms on good fiber/4G), avoiding call drops.

### 1.3 Offline Local Wi-Fi (Zero-Internet) Prototype Benchmark

Measured via `python3 offline-lan/lan_peer.py --selftest` (two isolated peers, UDP multicast `239.255.42.99`, no STUN/TURN, no central server):

- **Multicast peer discovery:** `105.1 ms`
- **Direct P2P SDP offer/answer exchange (`typ host`, Opus 48 kHz):** `6.7 ms`

---

## 2. Three-Tier Hybrid SIP / Private ENUM Architecture

```mermaid
flowchart TD
    A["SIM-less Caller (WebRTC / React Native / Linphone)"] --> B{"Internet & Router Check"}
    B -->|"No Internet (Same Wi-Fi Router)"| T1["Tier 1: Offline LAN P2P (offline-lan/lan_peer.py)"]
    T1 --> T1M["UDP Multicast / QR Pairing -> Direct TCP SDP -> DTLS-SRTP Opus (₹0.00/min)"]

    B -->|"Online (Wi-Fi / Tailscale)"| K["Kamailio 6.1 SIP Proxy + WSS Gateway"]
    K --> AC["Asterisk 22 Core (PJSIP + WebRTC WSS :8089)"]
    AC --> API["control-api FastAPI (/api/v1/route/resolve)"]
    API --> ENUM{"Private ENUM & Peered IP DB (private_enum_records)"}

    ENUM -->|"Reachable Local or Peered VoIP"| T2["Tier 2: ROUTE_FREE_IP (₹0.00/min)"]
    T2 --> T2M["WebRTC Opus / Classic G.711 Direct IP (or Peered SIP URI)"]

    ENUM -->|"Unreachable via IP (PSTN/Mobile)"| T3["Tier 3: ROUTE_MOCK_CARRIER (Lab: ₹0.35/min sim)"]
    T3 --> T3K["Kamailio Smart Trunk (codec-matched Opus/G.711 + Custom CLI/PAI)"]
    T3K --> MC["Asterisk Mock Carrier (+919999000001..000005)"]

    T2 --> CDR["PostgreSQL: call_detail_records (billsec + cost_inr)"]
    T3 --> CDR
    AC -.->|"Device Locked / Backgrounded"| PUSH["FCM Data-Only (Android ConnectionService) / PushKit (iOS CallKit)"]
```

### Routing Precedence & Zero-Transcoding Design
1. **Tier 1 (Offline LAN — ₹0.00/min):** Bypasses all servers; operates purely over link-local multicast/mDNS + out-of-band QR identity pairing (`fe80::/10` + SHA-256 peer fingerprint). Falls back to Tier 2 if router AP client isolation blocks direct P2P.
2. **Tier 2 (Private ENUM / Peered IP — ₹0.00/min):** Every dialed number is normalized and looked up in `private_enum_records` first. Both internal accounts (`1001`–`1003`, virtual DIDs) and peered VoIP networks (`+919800000001`–`000002`) resolve to `ROUTE_FREE_IP`.
3. **Tier 3 (Carrier Trunk Fallback — Lab ₹0.35/min simulated):** Unreachable E.164 targets fall back to `kamailio-trunk` (G.711) or `kamailio-trunk-opus` (Opus passthrough) with dynamic Caller ID (`X-Caller-ID` + `P-Asserted-Identity`), logging finalized `billsec` and pro-rata `estimated_cost_inr` into `call_detail_records`.

---

## 3. Indian Regulatory Context (TRAI / DoT) & Production Gates

1. **Bill-and-Keep / Zero Mobile Termination Charge (MTC):** Effective **January 1, 2021**, TRAI set domestic mobile termination charges (IUC) to **₹0.00/min**. Originating networks still bear switching, backbone transit, carriage, and licensed interconnect costs — so "zero IUC" reduces PSTN termination drag compared to pre-2021, but does **not** make real PSTN breakout literally ₹0.
2. **DoT Unified License — VNO (`UL-VNO`):** To legally issue E.164 Indian virtual numbers and interconnect Internet Telephony (VoIP) with the PSTN/PLMN in production, a platform must hold (or partner with) an authorized **TSP / UL-VNO** license holder. Unlicensed PSTN-to-VoIP **toll bypass** is strictly prohibited.
3. **KYC & Lawful Interception (LI):** Even though our R&D lab strictly enforces **Zero SMS OTP** (email, Ed25519 keypairs, passkeys), production PSTN-outbound Indian numbers require regulatory **subscriber KYC** and **voice Lawful Interception** compliance via the licensed NSO/VNO partner. Pure Tier 1 (Offline LAN) and closed-group Tier 2 IP-to-IP voice apps avoid PSTN interconnect obligations.

---

## 4. Unit-Economics Break-Even Model (Illustrative Estimates)

> **Important:** The figures below are **illustrative planning estimates** (not vendor quotes). Only the bandwidth (`0.58 MB/min` Opus) and lab mock rate (`₹0.35/min`) come directly from our local stack.

### 4.1 Per-Active-User Monthly Variable Cost (Illustrative, 300 total min/MAU/month)

Assume an average SIM-less active user consumes **300 minutes/month**, with variable **PSTN offload ratio `p`** (fraction of minutes falling back to Tier 3):

| Cost Component | Unit Assumption *(Estimate)* | Formula | Value at `p = 10%` | Value at `p = 30%` | Value at `p = 100%` |
| --- | --- | --- | --- | --- | --- |
| Tier 1/2 media relay / egress *(TURN ~20% of IP mins)* | ₹0.004 / min avg egress *(self-hosted)* | `300 × (1 − p) × 0.20 × ₹0.004` | ₹0.22 | ₹0.17 | ₹0.00 |
| Tier 3 wholesale PSTN / UL-VNO breakout | ₹0.35 / min *(lab mock rate)* | `300 × p × ₹0.35` | ₹10.50 | ₹31.50 | ₹105.00 |
| Dedicated DID (1:1 static) | ₹25 / DID / month *(est.)* | Static vs. **1:10 dynamic pool** | ₹2.50 *(pooled)* | ₹2.50 *(pooled)* | ₹25.00 *(static)* |
| Signaling, DB, push & ops | ₹1.50 / MAU / month *(est. at scale)* | Fixed amortised infra | ₹1.50 | ₹1.50 | ₹1.50 |
| **Total Monthly Cost / MAU** | — | — | **₹14.72** | **₹35.67** | **₹131.50** |

*(At ₹0.15/min wholesale bulk VNO rate instead of ₹0.35/min, `p = 10%` drops to **₹8.72/MAU/month**.)*

### 4.2 Break-Even Equation ("Free to Users")

Let:
- $R_{\text{ad}}$ = net monthly ad / rewarded-minute revenue per free MAU (illustrative India utility-app eCPM range: **₹4–₹12/MAU/month**)
- $C_{\text{pool}}$ = monthly pooled DID + infra cost per MAU (**~₹4.00/MAU/month** with 10:1 dynamic pooling vs. **₹26.50** with 1:1 static DIDs)
- $c_{\text{pstn}}$ = wholesale Tier 3 breakout cost per minute (**₹0.15–₹0.35/min**)
- $M_{\text{pstn}}$ = monthly PSTN fallback minutes per user

Self-sustaining free tier requires:

$$
R_{\text{ad}} + R_{\text{B2B subsidy}} \ge C_{\text{pool}} + (M_{\text{pstn}} \times c_{\text{pstn}})
$$

**Example break-even thresholds (with 10:1 dynamic DID pooling, $C_{\text{pool}} = ₹4.00$):**

| Subsidy Source | Net Revenue / Free MAU | Max Free PSTN min @ ₹0.35/min | Max Free PSTN min @ ₹0.15/min | Tier 1/2 IP Share Needed (of 300 min) |
| --- | --- | --- | --- | --- |
| Opt-in ads only (conservative) | ₹8.00 | **11 min/mo** | **26 min/mo** | **91% – 96%** |
| Opt-in ads (high engagement) | ₹15.00 | **31 min/mo** | **73 min/mo** | **76% – 90%** |
| 10% B2B seats @ ₹199/mo *(~₹19.90/free MAU)* | ₹20.00 | **45 min/mo** | **106 min/mo** | **65% – 85%** |
| Combined ads + 10% B2B seats | ₹28.00 | **68 min/mo** | **160 min/mo** | **47% – 77%** |

### Key Strategic Takeaways
1. **Dynamic number pooling saves ~₹22.50/MAU/month** at a 10:1 ratio compared to assigning permanent static DIDs to inactive users — validating the `pool_status` + `reclaim_idle_numbers()` engine we built in Phase 2.
2. **Tier 1/2 routing must dominate:** Pure "free unlimited PSTN calling" funded solely by ads loses money above ~11–31 PSTN min/month. The winning free-to-user model is **unlimited free Tier 1/2 (Offline LAN + IP/ENUM)** paired with a **capped free PSTN quota** (or rewarded ad minutes) plus **B2B multi-number seats** paying for static dedicated DIDs.

---

## 5. Impact on Call_Helper Architecture

- **Built at ₹0 locally:** Full 3-tier routing stack, SIM-less auth (password + Ed25519), dynamic DID pooling + reclaim, strict `mkcert` WebRTC Opus dialer, Tailscale cross-Wi-Fi script, Offline LAN P2P prototype, and React Native `ConnectionService`/`CallKit` bridge stubs.
- **Design constraints validated:** No `codec_opus.so` transcoder in minimal Debian Asterisk requires codec-matched trunks (`kamailio-trunk` G.711 vs. `kamailio-trunk-opus` Opus); WebRTC WSS endpoints need `rewrite_contact=yes` while Kamailio-proxied UDP endpoints need `rewrite_contact=no`.
- **Production gates before public launch:** DoT `UL-VNO`/TSP interconnect partnership, KYC + Lawful Interception (LI), hardware-signed FCM/APNs push certificates, and `coturn` public IP/TLS deployment.

## 6. Open Questions & Next Verification Steps

1. Run `infra/scripts/setup-tailscale.sh` with a physical SIM-less Android phone on a mobile hotspot to verify cross-Wi-Fi direct WireGuard RTT and real speaker/mic audio echo.
2. Test `offline-lan/lan_peer.py` across two physical devices connected to a home router with the WAN cable unplugged (confirm AP client isolation is off).
3. Wire `control-api` push-notification dispatcher stub to simulate FCM data-only wake-up latency before building the full Android/iOS native binaries.

## 7. References

- IETF RFC 3261 — SIP: Session Initiation Protocol — https://datatracker.ietf.org/doc/html/rfc3261
- IETF RFC 3327 — SIP Extension Header Field for Registering Non-Adjacent Contacts (`Path`) — https://datatracker.ietf.org/doc/html/rfc3327
- IETF RFC 3551 — RTP Profile for Audio and Video Conferences (G.711 PCMU 64 kbps) — https://datatracker.ietf.org/doc/html/rfc3551
- IETF RFC 6116 — E.164 Number Mapping for the Dynamic Delegation Discovery System (ENUM) — https://datatracker.ietf.org/doc/html/rfc6116
- IETF RFC 7118 — The WebSocket Protocol as a Transport for SIP — https://datatracker.ietf.org/doc/html/rfc7118
- IETF RFC 8445 — Interactive Connectivity Establishment (ICE) — https://datatracker.ietf.org/doc/html/rfc8445
- IETF RFC 8656 — Traversal Using Relays around NAT (TURN) — https://datatracker.ietf.org/doc/html/rfc8656
- TRAI Zero IUC / Bill-and-Keep & Interconnection Frameworks — https://www.trai.gov.in / https://pib.gov.in
- DoT Unified License (VNO) Guidelines — https://dot.gov.in
- Meshenger Serverless Offline LAN P2P Calling Architecture — https://github.com/meshenger-app/meshenger-android

---

## 8. Tier 1: Zero-Internet Offline LAN Benchmarks (Phase 5A)

Measured directly with real **DTLS-SRTP encrypted Opus** audio (`aiortc 1.18.0` + Chromium WebRTC, host-only LAN ICE, **zero STUN/TURN, zero Kamailio/Asterisk, zero public internet requests**):

### 8.1 CLI Headless `aiortc` ↔ `aiortc` (`offline-lan/lan_peer.py --selftest`, 3.5 s 440 Hz tone)

| Metric | Measured Value |
| --- | --- |
| UDP multicast discovery (`239.255.42.99`) | **`51.1 ms`** |
| ICE + DTLS-SRTP connect time (host-only) | **`56.9 ms`** |
| Negotiated codec | **`audio/opus`** (48 kHz) |
| Packets TX / RX (each peer, 3.5 s) | **`176 / 176`** (`0` lost, **`0.0%`** loss) |
| Payload bytes TX / RX (each peer) | **`52,828 B`** (`300.2 B/pkt`, **`120.7 kbps`** `aiortc` default Opus music/tone profile) |
| Decoded audio frames / nonzero RMS frames | **`172 / 172`** (`lastRms = 1671.47`, `peakRms = 1688.12`) |

### 8.2 Browser ↔ Browser HTTPS (`offline-lan/test_lan_webrtc.mjs`, `mkcert` TLS)

| Peer | ICE State | Codec | RTT | TX Packets / Bytes | RX Packets / Bytes | Derived Payload Bitrate (TX / RX) |
| --- | --- | --- | --- | --- | --- | --- |
| **Browser A (`alice-browser`)** | `connected` | `audio/opus` | **`0 ms`** | `102 pkts / 5,387 B` | `102 pkts / 5,087 B` | **`21.1 kbps / 20.0 kbps`** |
| **Browser B (`bob-browser`)** | `connected` | `audio/opus` | **`0 ms`** | `124 pkts / 6,168 B` | `124 pkts / 6,943 B` | **`19.9 kbps / 22.4 kbps`** |

- **Offline integrity:** Confirmed **`0` outbound public internet requests** from either browser context.
- **Console / page errors:** **`0`** (including inline SVG data-URI favicon + `/favicon.ico` `204`).
- **Baseline git tag:** `v0.4.5-hardened-lab` (`06cfa6d`) locked after fixing parallel-forked `billsec = 0` via `DIALEDTIME` / `ANSWEREDTIME` in `extensions.conf` (CDR #53: `1004 → 1001`, `ANSWERED`, `duration_sec = 7`, `billsec = 4`, `₹0.0000`).

---

## 9. Phase 5B: Real SIM-less Android Hardware Benchmarks

Executed via `web-dialer/scripts/android-real-device-call-test.mjs` controlling **Desktop Chromium on Mac (`1001`)** + **real Chrome `159.0.8154.112` on USB-connected Android handset (`1002`)** over CDP (`:9222`).

### 9.1 Hardware & Network Profile

| Property | Measured Value |
| --- | --- |
| Device Model | `22021211RI` (POCO F4 5G / `munch_in`) |
| OS / SDK | Android `14` (SDK `34`) |
| SIM State (`gsm.sim.state`) | **`ABSENT,ABSENT`** (genuinely SIM-less) |
| Android Wi-Fi IP (`wlan0`) | `192.168.1.42/24` *(Mac `en0`: `192.168.1.38/24`)* |
| ICMP Wi-Fi Ping (3 pkts) | `0%` loss, `min/avg/max = 27.4 / 126.3 / 312.8 ms` *(power-save spike on seq 3)* |
| Offline LAN UI (`https://192.168.1.38:8765/`) | **PASS** — loaded directly over shared Wi-Fi (`peer_id=d15ab98727240162`) |

### 9.2 Live Cross-Call Telemetry (`audio/opus`, real `wlan0` UDP candidates)

Clean rerun (`web-dialer/scripts/android-real-device-call-test.mjs`, exit `0`, **`0%` packet loss across all 4 tests**):

| Test | Endpoint | ICE State | Local Candidate | RTT | Jitter | Loss | TX / RX Pkts (Delta) | CDR Row |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Test 1** (`1001 → 1002`) | Mac (`1001`) | `connected` | `prflx:172.28.0.0:52783` | `1 ms` | `14 ms` | **`0%`** | `400 (+250)` / `291 (+250)` | `#58` `ROUTE_FREE_IP`, `ANSWERED`, `dur=11`, `billsec=8`, `₹0.0000` |
| **Test 1** (`1001 → 1002`) | **Android (`1002`)** | `connected` | `host:192.168.1.42:44265` | `293 ms`* | `11 ms` | **`0%`** | `293 (+250)` / `294 (+251)` | *(same call)* |
| **Test 2** (`1002 → +919800000001`) | **Android (`1002`)** | `connected` | `host:192.168.1.42:42854` | **`9 ms`** | `11 ms` | **`0%`** | `246 (+199)` / `228 (+197)` | `#59` `ROUTE_FREE_IP`, `ANSWERED`, `dur=5`, `billsec=5`, `₹0.0000` |
| **Test 3** (`1002 → +919999000001`, CLI=`1002`) | **Android (`1002`)** | `connected` | `host:192.168.1.42:37297` | **`26 ms`** | `10 ms` | **`0%`** | `192 (+150)` / `165 (+150)` | `#60` `ROUTE_MOCK_CARRIER`, `ANSWERED`, `dur=6`, `billsec=6`, `₹0.3500/min` (`₹0.0350` est.) |

*\*Power-save RTT spike also seen on ICMP ping seq 3 (`312.8 ms`); earlier baseline run observed `~21.8–22.4%` uplink loss during a burst coinciding with that radio power-save window, while the clean rerun hit `0%` loss across every test. One minor Android console warning was logged during Test 4's simultaneous teardown/restart window: `sip.Invitation | Invalid session state Establishing`.*

### 9.3 Real Hardware Wi-Fi Flicker & `restartIce()` Recovery

| Metric | Measured Value |
| --- | --- |
| Simulated outage | `adb shell svc wifi disable` → 2 s → `svc wifi enable` |
| Pre-drop state | `ice=connected`, `tx=44`, `rx=47`, `rtt=9 ms`, `jitter=1 ms`, `iceRestartCount=0` |
| Post-recovery state | **`recovered=true`**, `ice=connected`, **`iceRestartCount=2`** *(CDR `#61`: `dur=13`, `billsec=10`, `₹0.0000`)* |
| Total outage + Wi-Fi re-assoc + media resume | **`9,416 ms`** *(call remained `ESTABLISHED`, never hung up)* |
| Post-recovery RTT / Jitter / Loss / TX / RX | **`25 ms` / `1 ms` / `0%` / `492 pkts` / `156 pkts`** |

### 9.4 Real-Router Tier 1 Offline LAN Check (`lan_peer.py`, Direct Wi-Fi — No `localhost` Tunnel)

| Check | Measured Value |
| --- | --- |
| Direct HTTPS access from Android Chrome (`192.168.1.42`) to Mac (`https://192.168.1.38:8765`) | **PASS** (`HTTP 200`, loaded over real Wi-Fi router; zero AP client isolation) |
| UDP multicast beacon (`callhelper-offline-lan-v2`) | **Mac-side RX confirmed** (`from=('192.168.1.38', 50436)`); Android userspace multicast RX was **not** independently probed (no Python/Termux listener on Android shell) |
| Direct cross-device WebRTC host-to-host candidate pair | **`192.168.1.42:40863 <-> 192.168.1.38:50695`** (`typ host` UDP on both devices; `/qr-card` used to bypass a background browser tab polling `/api/peers?browser=1`) |
| Android Chrome telemetry (`audio/opus`) | `rtt=11 ms`, `jitter=2 ms`, `tx=171 pkts (9,381 B)` (speech-mode Opus), `rx=173 pkts (51,932 B)` (Mac 440 Hz tone Opus) |
| Mac `aiortc` telemetry (`audio/opus`) | `packetsSent=174 (52,228 B)`, `packetsReceived=171 (9,381 B)`, **`packetsLost=0`**, `decodedFrames=167`, **`nonzeroRmsFrames=83`**, `lastRms=0.27`, `peakRms=10.79` |
| Outbound public internet requests | **`0`** (verified during earlier same-router UI load on `https://192.168.1.38:8765/`) |

> **Note on `ice` field capture:** In the direct `/qr-card` script, `iceConnectionState` printed `"closed"` only because it was sampled *after* `pc.close()`; active DTLS-SRTP media is proven directly by the selected real-LAN candidate pair (`192.168.1.42:40863 <-> 192.168.1.38:50695`), genuinely asymmetric cross-device RTP byte counts (`9,381 B` vs `51,932 B`), `0` lost packets, and `167` decoded Opus frames (`83` non-zero RMS frames, `peakRms=10.79`) on Mac `aiortc`.

> **Real-radio takeaway:** Real Wi-Fi power-save bursts can cause brief RTT spikes (`~293–313 ms`) and intermittent uplink loss (`0%` on the clean rerun vs. `~22%` on an earlier power-save burst). Opus FEC/PLC keeps speech intelligible, and disabling Wi-Fi power-save / enabling WMM Voice QoS (`DSCP EF`) is the recommended next tuning step for production mobile clients.

### 9.5 Phase 5B.1: Uplink Packet-Loss Root Cause, Tuning & Before vs. After

**Root-cause diagnosis:**
1. **Host & Docker UDP buffers are clean:** `netstat -s -p udp` on macOS reported **`0 dropped due to full socket buffers`**, and `/proc/net/snmp` across all three Asterisk containers showed **`InErrors=0`, `RcvbufErrors=0`, `SndbufErrors=0`** (`asterisk-core`: `3,527` rx / `3,489` tx, `peer-voip`: `509` rx / `486` tx, `mock-carrier`: `259` rx / `235` tx).
2. **Android 2.4 GHz Wi-Fi power-save confirmed:** `adb shell dumpsys wifi` on `RITIK111-2.4G` (`RSSI: -32 dBm`, `300 Mbps`, `2462 MHz`) reported **`mSuspendOptimizationsEnabled true`** and **`mPowerSaveDisableRequests 0`**. A 5-second ICMP ping (`ping -c 25 -i 0.2 192.168.1.42`) showed `0.0%` loss with a periodic **1-second beacon sleep spike** (`~113–122 ms` every 5th packet vs. `8–11 ms` baseline, `min/avg/max/stddev = 7.73 / 38.57 / 122.08 / 43.57 ms`).
3. **Additional real bug caught & fixed:** Recreating `asterisk-core` gave it a random Docker container ID (`9e1bba61b94f`) starting with a digit, which SIP.js strictly rejects in `From:` headers (RFC 3261 `toplabel` must start with `ALPHA`), dropping `OPTIONS` keepalives and marking contacts `Unavail`. Fixed permanently by setting explicit `hostname:` (`asterisk-core`, `asterisk-peer-voip`, `asterisk-mock-carrier`) in `infra/docker-compose.yml`.
4. **Tuning applied across all 3 Asterisk 22 instances + WebRTC client:**
   - Added `codecs.conf` (`[plc] genericplc => true`, `[opus] fec=yes`, `dtx=no`, `packet_loss=15`, `application=voip`, `max_playback_rate=48000`, `bitrate=auto`). *(Note: ARM64 Debian lacks Digium's binary `codec_opus.so` transcoder; Opus runs in native pass-through via `res_format_attr_opus.so`, and live SIP logger confirmed **`a=fmtp:111 minptime=10;useinbandfec=1`** and **`a=fmtp:107 minptime=10;useinbandfec=1`** negotiated end-to-end.)*
   - Enabled Asterisk 22 read-side adaptive jitter buffer **`Set(JITTERBUFFER(adaptive)=200,1000,40)`** (`func_jitterbuffer.so`) in `extensions.conf` on `asterisk-core`, `asterisk-peer-voip`, and `asterisk-mock-carrier`. *(In Asterisk 22 `chan_pjsip`, legacy `chan_sip` `jbenable`/`jbimpl`/`jbmaxsize` flags are replaced by `JITTERBUFFER(adaptive)`.)*
   - Set **`tos_audio=ef` (`184`)** and **`cos_audio=5`** on static PJSIP templates/trunks to request WMM Voice (`AC_VO`) priority.
   - Guarded `answerCall()` (`session.state !== SessionState.Initial`) and `triggerIceRestartInternal()` (`reinviteInFlightRef`) in `web-dialer/src/lib/useSipPhone.ts`, eliminating the earlier `Invalid session state Establishing` console error.

**Before vs. After (`android-real-device-call-test.mjs`):**

| Test | Before (Run 1: `#54–#56`) Loss / Jitter / RTT | After Phase 5B.1 (Run `#65–#68`) Loss / Jitter / RTT | CDR Row & Status |
| --- | --- | --- | --- |
| **Test 1** Mac `1001` RX (from Android) | **`22.22%`** / `10 ms` / `1 ms` | **`0%`** / `11 ms` / `0 ms` | `#65` `ROUTE_FREE_IP`, `ANSWERED`, `dur=9`, `billsec=6`, `₹0.0000` |
| **Test 1** Android `1002` RX (from Mac) | `0%` / `2 ms` / `9 ms` | **`0%`** / `3 ms` / `12 ms` | *(same call)* |
| **Test 2** Android → Peered VoIP (`+919800000001`) | **`21.83%`** / `14 ms` / `11 ms` | **`0%`** / `11 ms` / `15 ms` | `#66` `ROUTE_FREE_IP`, `ANSWERED`, `dur=5`, `billsec=5`, `₹0.0000` |
| **Test 3** Android → Mock Carrier (`+919999000001`, CLI=`1002`) | **`22.43%`** / `22 ms` / `8 ms` | **`0%`** / `8 ms` / `11 ms` | `#67` `ROUTE_MOCK_CARRIER`, `ANSWERED`, `dur=5`, `billsec=5`, `₹0.3500/min` (`₹0.0292`) |
| **Test 4** Real Wi-Fi Flicker + `restartIce()` | `recovered=true`, `9,343 ms`, `iceRestarts=2`, stuck `#57` `ROUTED` | **`recovered=true`, `10,236 ms`, `iceRestarts=1`, `0%` loss** *(survived DHCP IP change `192.168.1.42 → 192.168.1.37`)* | `#68` `ROUTE_FREE_IP`, **`ANSWERED`, `dur=14`, `billsec=11`**, `₹0.0000` |

- **New stuck `ROUTED` rows after Phase 5B.1 run:** **`0`** (historical `#57` predates the Test 4 teardown fix).
- **Android Chrome console errors:** **`0`**.
- **Upgraded Tier 1 Direct UI P2P Check (`https://192.168.1.38:8765/`, clicking `Call Local AIORTC Node` directly on Android Chrome — zero tunnel, zero Asterisk/Kamailio, zero STUN/TURN):**
  - Connected in **`641 ms`**, live **`iceConnectionState: "connected"`**, `connectionState: "connected"`, `codec: "audio/opus"`, `rttMs: 24`, Android `tx=158 (5,856 B)` / `rx=158 (47,444 B)`.
  - Mac `aiortc` live: `iceConnectionState: "completed"`, **`dtlsState: "connected"`**, `tx=172 (51,633 B)` / `rx=171 (6,317 B)`, **`packetsLost: 0`**, `decodedFrames: 167`, `nonzeroRmsFrames: 9`, `peakRms: 18.67`.
  - **`EXTERNAL_REQUESTS: []`**, **`CONSOLE_ERRORS: []`**.



---

## 10. Phase 7: Zero-Install 1-Tap WebRTC Guest Link Benchmarks

Executed via `web-dialer/scripts/test-phase7-guest-link.mjs` between **authenticated Mac Desktop (`1001`)** and **completely logged-out real Chrome on SIM-less Android (`22021211RI`, Android `14`, `gsm.sim.state=ABSENT,ABSENT`)** opening `/c/<token>` with zero app install, zero signup, and cleared storage.

### 10.1 Security & Lifecycle Controls
- **128-bit URL-safe single-use tokens** (`secrets.token_urlsafe(16)`), default 10-minute TTL (`ttl_seconds=600`).
- **Toll-fraud isolation:** Ephemeral `guest_<shortid>` accounts are provisioned in PostgreSQL PJSIP Realtime with `context='from-guest'`, and `control-api` locks routing strictly to the link's `creator_account` (`ROUTE_GUEST_WEB_IP`, `₹0.0000/min`). Attempting to dial a carrier/PSTN target returns `ROUTE_GUEST_DENIED` (`Hangup(21)`).
- **Rate limiting:** Unauthenticated `GET /api/v1/guest-links/{token}` and `POST /api/v1/guest-links/{token}/accept` enforce a per-IP sliding window (`HTTP 429`).
- **Automatic cleanup:** Both hangup (`complete_cdr` / `POST /complete`) and a 30-second background TTL reaper mark links `COMPLETED`/`EXPIRED` and delete `guest_*` rows from `ps_endpoints`, `ps_auths`, and `ps_aors`.

### 10.2 Measured Live Benchmarks

| Metric | Measured Value |
| --- | --- |
| Guest page load (`/c/<token>`, logged-out Android Chrome) | **`888 ms`** (zero login wall) |
| 1-tap `Answer Call` → `ESTABLISHED` (ephemeral WSS register + INVITE + Mac answer) | **`8,369 ms`** |
| Mac (`1001`) WebRTC telemetry | `ice=connected`, `audio/opus`, `rtt=1 ms`, `loss=21.03%`*, `tx=249 pkts (13,899 B)`, `rx=184 pkts (10,520 B)` |
| Logged-out Android Guest (`guest_f71a2b4a`) telemetry | `ice=connected`, `audio/opus`, `loss=0%`, `tx=269 pkts (15,130 B)`, `rx=271 pkts (15,698 B)` |
| PostgreSQL CDR Row | **`#85`**: `guest_f71a2b4a \| 1001 \| ROUTE_GUEST_WEB_IP \| ANSWERED \| billsec=6 \| cost_per_min_inr=0.0000 \| estimated_cost_inr=0.0000` |
| Re-opening `/c/<token>` after hangup | **`HTTP 410 Gone`**; UI displays `"This one-time call link has expired."` |
| Ephemeral Realtime purge | `link_status=COMPLETED`, `ps_endpoints=0`, `ps_auths=0`, `ps_aors=0` (`remaining_ep=0`) |
| `control-api` Pytest suite | **`9 passed in 0.47s`** (includes single-use `410`, destination lock, hangup cleanup, TTL expiry, and `429` rate limit) |

*\*Consistent with Section 9.5, the intermittent `21.03%` uplink loss on Mac RX reflects Android's 2.4 GHz Wi-Fi DTIM power-save (`mSuspendOptimizationsEnabled=true`); Android downlink RX measured `0%` loss.*

---

## 11. Phase 8: Strict-NAT Coturn TURN Relay & Dual-Network (LAN / Tailscale) Benchmarks

### 11.1 Dual-Network Profile (`NETWORK_MODE=lan|tailscale`)
- **Tailscale CLI installed:** `tailscale 1.106.7` (`arm64`, Homebrew bottle — awaiting one-time user login via `tailscaled` + `tailscale up` for unplugged cross-Wi-Fi field testing).
- **`infra/scripts/setup-tailscale.sh`:** Dynamically detects LAN IP (`en0`) and Tailscale IPv4 (`100.x.x.x`), regenerates `mkcert` SANs (`localhost`, `127.0.0.1`, LAN IP, optional Tailscale IP, `::1`), updates `NETWORK_MODE`, `HOST_LAN_IP`, `HOST_TAILSCALE_IP`, and `EXTERNAL_MEDIA_IP` in gitignored `infra/.env`, and recreates TLS/media containers (`asterisk-core`, `coturn`, `kamailio`, `control-api`) with zero `adb reverse` dependency in `tailscale` mode.
- **Control API & Coturn:** `control-api` now emits `stun:<media_ip>:3478`, `turn:<media_ip>:3478?transport=udp`, and `turn:<media_ip>:3478?transport=tcp` using ephemeral HMAC-SHA1 REST credentials, allowing USB-attached phones on Wi-Fi (and unplugged phones over Tailscale) to allocate UDP relay sockets cleanly.

### 11.2 Measured Forced TURN Relay Overhead (`iceTransportPolicy = "relay"`)

Executed via `web-dialer/scripts/test-phase8-turn-relay.mjs` with **both** Mac (`1001`) and Real SIM-less Android (`1002`, `22021211RI`, Android `14`) toggled to `relay`-only mode in the **Network Lab** UI:

| Metric | Direct P2P / Host (`all`, Phase 5B.1 `#65`) | Forced Coturn TURN Relay (`relay`, Phase 8) | Measured Relay Delta |
| --- | --- | --- | --- |
| Selected candidate pair (Mac) | `host ↔ prflx` (`192.168.139.3`) | **`relay ↔ host`** (`relay(prflx):172.28.0.50:49199` via `turn:192.168.1.38:3478?transport=udp`) | Full relay hop |
| Selected candidate pair (Android) | `host ↔ prflx` (`192.168.1.42`) | **`relay ↔ host`** (`relay(prflx):172.28.0.50:49170` via `turn:192.168.1.38:3478?transport=udp`) | Full relay hop |
| Mac RTT / Jitter / Loss | `0 ms` / `11 ms` / `0%` | **`1 ms` / `9 ms` / `0%`** | `+1 ms` RTT |
| Android RTT / Jitter / Loss | `12 ms` / `3 ms` / `0%` | **`39 ms` / `19 ms` / `0%`** | `+27 ms` RTT, `+16 ms` jitter |
| Opus RTP packets (Mac tx / rx) | `300 / 296` | **`300 (17,756 B) / 274 (18,471 B)`** | `0%` fatal drops |
| Opus RTP packets (Android tx / rx) | `297 / 294` | **`275 (18,532 B) / 292 (17,274 B)`** | `0%` fatal drops |
| Call setup time (`Call Now` → `ICE connected` + RTP) | ~3 s | **`6,549 ms`** | `+~3.5 s` (TURN `ALLOCATE` + `CHANNEL_BIND`) |
| Coturn server-verified relay usage | N/A | **`32` matching log lines**: `ALLOCATE`, `CREATE_PERMISSION`, `CHANNEL_BIND`; Mac session `rp=322 (28,445 B) / sp=293 (27,906 B)`; Android session `rp=297 (29,705 B) / sp=313 (27,438 B)` | Verified on Coturn |

> **Dual-homed Docker TURN quirk:** When Coturn advertises `external-ip=192.168.1.38/172.28.0.50` while Asterisk sits on the Docker bridge (`172.28.0.30`), Chromium sees the peer-facing relay address `172.28.0.50` and labels the candidate `prflx` while attaching `url: "turn:192.168.1.38:3478?transport=udp"` and `relayProtocol: "udp"`. `useSipPhone.ts` detects these attributes and displays `relay ↔ host` accurately (`relay(prflx):172.28.0.50:<port>`).

### 11.3 Regression & Unplugged Cross-Wi-Fi Field Kit
- `infra/scripts/cross_wifi_diagnostics.py` monitors Tailscale status/peers, Asterisk `pjsip show contacts`, Coturn allocation/relay events, Control API health, and recent CDR routes.
- Full regressions passed: **`kamailio -c` → `config file ok`**, **`pytest -q` → `9 passed in 0.47s`**, **`tsc --noEmit` → `TSC_OK`**.

---

## 12. Phase 10: Native Android APK Lock-Screen Benchmarks (`com.callhelper.wifiphone`)

*(Numbered Section 12 because Section 11 covers Phase 8 Coturn TURN relay benchmarks.)*

Built standalone Kotlin + Jetpack Compose APK (`mobile-app/android/`, AGP `9.0.1`, Gradle `9.6.1`, JDK `17.0.20.1`, `targetSdk = 34`, `minSdk = 26`, `compileSdk = 36`) using `androidx.core:core-telecom:1.1.0`, `io.github.webrtc-sdk:android:150.7871.10`, and a pure-Kotlin RFC 7118 SIP-over-WSS client (`OkHttp`).

### 12.1 Zero-Cost & Local TLS Trust Profile
- **₹0 Android-only build** (no Apple \$99/yr developer fee, no Google Play/paid SDKs, no Firebase `google-services.json` required for local lab; clean `FcmWakeupHook` ready for free Firebase Spark later).
- **Zero `adb reverse`:** Local `mkcert` root CA (`rootCA.pem`) is copied at build time to gitignored `res/raw/callhelper_root_ca.pem` and trusted natively via `network_security_config.xml`.
- **Radio power-save mitigation:** `CallForegroundService` acquires `WifiManager.WIFI_MODE_FULL_LOW_LATENCY` during active calls, reducing Android 2.4 GHz uplink burst loss from **`20.75–22.43%` (browser Chrome)** down to **`1.43%` (native APK)**!

### 12.2 Live Locked-Screen Hardware Proof (`mobile-app/scripts/test-android-apk-locked-ring.mjs`)

| Metric | Measured Value |
| --- | --- |
| APK Build (`gradle assembleDebug`) | **`BUILD SUCCESSFUL in 10s`** (`62 MB` debug APK; `RECORD_AUDIO`, `POST_NOTIFICATIONS`, `USE_FULL_SCREEN_INTENT` all `granted=true`) |
| Device / OS / SIM State | `22021211RI` (POCO F4 5G), Android `14` (SDK `34`), **`ABSENT,ABSENT`** (SIM-less) |
| Direct Wi-Fi Registration (`adb reverse --remove-all`) | **PASS** — `1002` `Avail`, `RTT = 38.283 ms` directly over `wlan0` → `192.168.1.38` |
| Locked State Before Call | `mWakefulness=Dozing` (`KEYCODE_SLEEP`) |
| Wake Latency (`INVITE` → `mWakefulness=Awake`) | **`579 ms`** *(prior run: **`155 ms`**; `6,113 ms` from click includes Mac Chromium ICE gather)* |
| Native Android Telecom Registration (`dumpsys telecom`) | **PASS** — `Call id=0fd5dd71-a798-409d-aaf7-ae7dffeb1085`, `state=RINGING`, `voip=true`, `isCoreTelecomAccount=true` |
| Mac (`1001`) WebRTC Telemetry | `ice=connected`, `codec=audio/opus`, `rtt=0 ms`, **`loss=1.43%`**, `tx=300 pkts (17,902 B)`, `rx=276 pkts (20,456 B)` |
| Native Android APK (`1002`) `RTCStats` | `ice=connected`, `codec=audio/opus`, `tx=262 pkts`, `rx=274 pkts`, **`rtt=21.0 ms`** |
| PostgreSQL CDR Row | **`138 \| 1001 \| 1002 \| ROUTE_FREE_IP \| ANSWERED \| billsec=6 \| 0.0000`** |

> **Key fix during Phase 10 verification:** First locked answer attempt sent `m=audio 9 / c=IN IP4 0.0.0.0` (0 ICE candidates) because the 2 s gather cap expired before Android Wi-Fi emitted its first candidate after waking from Doze. Waiting up to 4.5 s for `firstCandidate` + a 600 ms grace window fixed SDP gathering permanently (`ICE -> connected` in `303 ms`).

---

## 13. Phase 13: Unplugged Cross-Wi-Fi (Tailscale + Hardened Coturn) Benchmarks

*(Note: Phase 10 already occupied Section 12 above, so Phase 13 is appended as Section 13.)*

### 13.1 Isolated Cross-Network Topology (Zero USB / Zero `adb reverse`)

| Endpoint | Physical Network | Tailscale IPv4 | SIM State | Transport / Path |
| --- | --- | --- | --- | --- |
| Mac Host (`one-piece`) | `192.168.1.38/24` (Wi-Fi `en0`) | `100.108.98.67` | — | `wss://100.108.98.67:8089/ws`, `turn:100.108.98.67:3478` |
| POCO F4 5G (`22021211RI`, Android 14) | **`10.212.7.35/24`** (separate Wi-Fi / hotspot) | `100.120.96.74` (`tun0`) | **`ABSENT,ABSENT`** | Wireless ADB (`100.120.96.74:39505`), **`adb reverse --list` empty** |
| Tailscale Overlay Path | — | WireGuard over DERP | — | Converged from `DERP(dfw)` (`636–905 ms`) → **`DERP(bom)`** (`364 ms`) |

- **Strict TLS over Tailscale:** `mkcert` certificate regenerated with SANs `localhost`, `127.0.0.1`, `192.168.1.38`, `100.108.98.67`, `::1`. Verified `curl --cacert "$(mkcert -CAROOT)/rootCA.pem" https://100.108.98.67:3000/control-health` → `{"status":"ok","service":"control-api"}` and bundled Android APK `callhelper_root_ca.pem` matches `rootCA.pem` byte-for-byte.
- **Next.js 16 fix:** Added dynamic `allowedDevOrigins` loader in `web-dialer/next.config.ts` reading `HOST_LAN_IP`, `HOST_TAILSCALE_IP`, and `EXTERNAL_MEDIA_IP` from `infra/.env` so Tailscale dev HMR succeeds cleanly.

### 13.2 Experimental Coturn 4.19 `100.64.0.0/10` Precedence Proof (Port `3479`)

Verified via raw RFC 5766 `ALLOCATE` + `CREATE_PERMISSION` inside `callhelper-coturn` with `denied-peer-ip=100.64.0.0-100.127.255.255`, `allowed-peer-ip=172.28.0.30`, and `allowed-peer-ip=100.100.10.20`:

| Test Peer IP | Purpose | Coturn 4.19 Response |
| --- | --- | --- |
| `172.28.0.30` | `asterisk-core` (allowed) | **`ALLOW (0x0108)`** |
| `100.100.10.20` | Exact Tailscale media IP (allowed) | **`ALLOW (0x0108)`** |
| `100.64.0.99` | Unallowed Tailscale CGNAT peer | **`DENY (0x0118, 403)`** |
| `172.28.0.10` | PostgreSQL container | **`DENY (0x0118, 403)`** |
| `169.254.169.254` | Cloud / link-local metadata | **`DENY (0x0118, 403)`** |

Result: **No rule relaxation required.** Coturn 4.19 lets `allowed-peer-ip=${EXTERNAL_MEDIA_IP}` strictly override `denied-peer-ip=100.64.0.0-100.127.255.255` for the single exact Tailscale IP while blocking the rest of `100.64.0.0/10` and all internal/metadata subnets.

### 13.3 Live Unplugged Cross-Wi-Fi Call Benchmarks

| Scenario | ICE Policy | Client Telemetry (`audio/opus`) | Asterisk `pjsip show channelstats` (`1002`) | Postgres CDR |
| --- | --- | --- | --- | --- |
| **Call A** (unplugged `1002 → 1001`) | `all` | Mac: `connected`, `pair="host ↔ prflx"`, `jitter=4 ms`, `loss=3.3%`, `tx=349 / rx=264 pkts`; POCO F4: `connected`, `jitter=36 ms`, **`loss=0%`**, `tx=538 / rx=355 pkts` (`12,387 ms` setup) | `rx=572 (0 lost, 0%, jitter=28 ms)`, `tx=573 (0 lost, 0%, jitter=18 ms)` | `#174` (`108s`), `#175` (`57s`), `#176` (`60s`) — `ROUTE_FREE_IP`, `ANSWERED`, `₹0.0000` |
| **Call B** (unplugged `1002 → 1001`) | **`relay`** (forced Coturn) | Mac: `connected`, **`pair="relay ↔ host"`**, `turn=turn:100.108.98.67:3478?transport=udp`, `rtt=1 ms`, `jitter=8 ms`, `loss=3.16%`, `tx=499 / rx=491 pkts`; POCO F4: `connected`, **`pair="relay ↔ host"`**, **`turn=turn:100.108.98.67:3478?transport=udp`**, `rtt=191 ms`, `jitter=15 ms`, **`loss=0%`**, `tx=580 / rx=449 pkts` (`14,755 ms` setup) | `rx=639 (0 lost, 0%, jitter=13 ms)`, `tx=524 (0 lost, 0%, jitter=21 ms, rtt=132 ms)` | **`#177 \| 1002 \| 1001 \| ROUTE_FREE_IP \| ANSWERED \| 13s \| 0.0000`** |

- **Hardened Coturn live logs (Call B):** **`48` `ALLOCATE`/`CREATE_PERMISSION`/`CHANNEL_BIND`/usage lines**, **`0` `403` errors** against `100.108.98.67`/`172.28.0.30`.
  - `1001` relay usage: `rp=608, rb=56264, sp=593, sb=53069` (peer: `rp=589, rb=48001, sp=603, sb=53371`)
  - `1002` relay usage: `rp=679, rb=54954, sp=547, sb=45873` (peer: `rp=543, rb=43418, sp=672, sb=54044`)
- **Mid-call `Restart ICE` note:** Triggered on Call A over DERP, which coincided with a transient Wireless ADB drop (`adb: device offline`) closing the CDP session while the audio call remained bridged (`#176` completed cleanly at `60s` `ANSWERED`, `₹0.0000`). A dedicated non-ADB drop/recovery measurement remains optional for a future field run over direct WireGuard UDP.

---

## 14. Phase 14: ₹0 Local `real_sip` Trunk & Safety Guardrail Validation

> **Scope note:** Per user choice to stay **100% ₹0 with zero external carrier signup**, this validation exercised the **real `TRUNK_MODE=real_sip` code path** (`real-pstn-trunk`, `PSTN_ALLOWLIST_CSV`, Asterisk `sub-check-pstn-allowlist`, `Dial(..., L(LIMIT_MS))` hard cutoff, `PSTN_DAILY_BUDGET_MINUTES`, `rtp_timeout=30`, `ROUTE_REAL_PSTN`, `ROUTE_BLOCKED_PSTN`, and `failover_real_pstn`) by temporarily pointing `REAL_SIP_HOST=172.28.0.40:5060` (`callhelper-mock-carrier`) as a local loopback carrier peer. `infra/.env` was reverted to `TRUNK_MODE=mock` immediately afterward.

### 14.1 Pre-Flight Hardening Applied
- **`infra/docker-compose.yml`:** Passed `PSTN_ALLOWLIST_CSV` into `asterisk-core` so Asterisk independently enforces the allowlist without trusting `control-api` alone.
- **`infra/asterisk-core/entrypoint.sh`:** Added `rtp_timeout=30`, `rtp_timeout_hold=300`, `timers=yes`, `timers_min_se=90`, `timers_sess_expires=1800`, and switched codec priority to `allow=opus,ulaw,alaw` on `[real-pstn-trunk]` for native ARM64 Opus passthrough (keeping G.711 fallback for G.711-only carriers).
- **`infra/asterisk-core/config/extensions.conf`:** Added `[sub-check-pstn-allowlist]` (`FILTER` + `SHIFT` exact-match loop against `ENV(PSTN_ALLOWLIST_CSV)`) before **every** `Dial()` to `real-pstn-trunk` (both `real_pstn` and `failover_real_pstn`) plus `L(${LIMIT_MS})` hard cutoff on real-PSTN failover. *(Fixed a live bug caught during Test 2: `FIELDNUM(ALLOW_CSV,\x2C,...)` returned `0` inside Asterisk 22 dialplan, blocking even allowlisted calls; replacing it with `SHIFT(ALLOW_CSV)` resolved exact matching cleanly.)*
- **`control-api/app/router_logic.py`:** Gated Phase 6 auto-failover in `real_sip` mode behind allowlist + daily budget checks, and counted `ROUTE_FAILOVER_CARRIER` (`metadata->>'real_pstn' = 'true'`) seconds toward `PSTN_DAILY_BUDGET_MINUTES`. *(Note: `control-api/app/config.py` clamps `PSTN_MAX_CALL_SECONDS` to a minimum floor of `15 s`.)*

### 14.2 Measured Live Verification Results (`web-dialer/scripts/test-phase14-pstn-guardrails.mjs`)

| Test | Scenario | WebRTC Telemetry (`audio/opus`) | Postgres CDR | Result |
| --- | --- | --- | --- | --- |
| **UI Badge** | Top bar in `real_sip` mode | — | — | **PASS** — `Trunk: Live PSTN (Allowlist Protected)` |
| **Test 1a** | API resolve non-allowlisted `+919999888877` | — | `#185 \| 1001 \| +919999888877 \| ROUTE_BLOCKED_PSTN \| FAILED \| PSTN_NUMBER_NOT_ALLOWLISTED` | **PASS** — HTTP `403` |
| **Test 1b** | Live WebRTC dial non-allowlisted `+919999000003` | Never reached `ESTABLISHED` | `#186 \| 1001 \| +919999000003 \| ROUTE_BLOCKED_PSTN \| FAILED \| PSTN_NUMBER_NOT_ALLOWLISTED \| 0s` | **PASS** — blocked before carrier |
| **Test 2** | Direct allowlisted `1001 → +919999000001` (`real-pstn-trunk`) | `ice=connected`, `rtt=1 ms`, `jitter=0 ms`, **`loss=0%`**, `tx=300 (+250)`, `rx=274 (+250)` | `#187 \| 1001 \| +919999000001 \| ROUTE_REAL_PSTN \| ANSWERED \| 6s \| ₹0.0350` | **PASS** |
| **Test 3** | IP-OFF auto-failover `1001 → +918000001002 → +919999000002` | `ice=connected`, `rtt=0 ms`, `jitter=1 ms`, **`loss=0%`**, `tx=300 (+250)`, `rx=284 (+250)` (`4,126 ms` ring-to-answer) | `#188 \| 1001 \| +918000001002 \| ROUTE_FREE_IP → ROUTE_FAILOVER_CARRIER \| IP_OFFLINE_UNAVAILABLE \| failover_ms=15 \| real_pstn=true \| ANSWERED \| 6s \| ₹0.0350` | **PASS** (`daily_used_seconds=12`) |
| **Test 4** | Live `Dial(..., L(15000))` hard auto-cutoff (no Hangup click) | `ice=connected`, `rtt=1 ms`, `jitter=2 ms`, **`loss=0%`**, `tx=200 (+150)`, `rx=175 (+150)` | `#189 \| 1001 \| +919999000001 \| ROUTE_REAL_PSTN \| ANSWERED \| 15s \| ₹0.0875` | **PASS** — cut off at **`15,018 ms`**, `0 active channels` |
| **Log Audit** | `INTERNAL_API_TOKEN` & `SIP_PASS_*` scan (`asterisk-core` + `control-api`) | — | — | **PASS** — `0` leak hits |

- **Trunk OPTIONS qualify (live `real_sip`):** `real-pstn-trunk/sip:172.28.0.40:5060 Avail 1.387 ms`, `rtp_timeout=30` verified live.
- **Note on real cellular SIM termination:** When an external SIP-to-PSTN carrier account (e.g., Twilio Elastic SIP Trunking or Plivo Zentrunk) is later entered in local gitignored `infra/.env`, the exact same `TRUNK_MODE=real_sip` code path, allowlist lock, `L(...)` cutoff, `rtp_timeout=30`, and daily budget circuit breaker activate automatically with zero code changes.

---

## 15. Phase 15: Deep-Doze Firebase Spark FCM Data-Only Wake-Up Benchmarks

### 15.1 Architecture & Zero-Cost Compliance
- **Firebase Project:** `call-helper-lab` on the **Spark (`$0/month`)** free plan (Google Analytics **OFF**, no billing/Blaze enabled).
- **Transport:** **FCM HTTP v1** (`POST https://fcm.googleapis.com/v1/projects/call-helper-lab/messages:send`) with `android.priority = "HIGH"`, `ttl = "25s"`, and strictly **data-only** payload (`type=INCOMING_CALL`, `call_id`, `caller_cli`, `callee_account`, `expires_at` — **no `notification` block** so Android always invokes `CallHelperFirebaseMessagingService.onMessageReceived()` in Deep Doze).
- **Offline / LAN Preservation:** Feature-flagged via `PUSH_PROVIDER=disabled|fcm` (`disabled` default in `.env.example`), and Gradle applies `com.google.gms.google-services` only when local gitignored `google-services.json` exists.
- **Secrets Hygiene:** `google-services.json`, `*firebase-adminsdk*.json`, and `infra/secrets/*.json` are gitignored (`mode 0600` on service account JSON). Android `SecureSessionStore` wraps the saved JWT with an `AndroidKeyStore` AES-256-GCM key and is excluded from cloud backup/device transfer.
- **Security Hardening:** `CallHelperFirebaseMessagingService` and `CallForegroundService` both remain `android:exported="false"`. `POST /api/v1/devices/push-token` and `DELETE /api/v1/devices/push-token/{device_id}` require JWT ownership matching the account; `POST /api/v1/push/incoming-call` requires `X-Internal-Token` and returns HTTP `404` through the Next.js proxy.

### 15.2 Live Deep-Doze Hardware Proof (`mobile-app/scripts/test-phase15-fcm-deep-doze.mjs`)

| Metric | Measured Value |
| --- | --- |
| Device / OS / SIM State | `22021211RI` (POCO F4 5G), Android `14` (SDK `34`), **`ABSENT,ABSENT`** (SIM-less) |
| APK Build (`./gradlew lintDebug assembleDebug`) | **`BUILD SUCCESSFUL`** (`FCM_CONFIGURED = true`, `0` errors, `0` `ExportedService` / `InsecureBaseConfiguration` / `Wakelock` / `WakelockTimeout`) |
| Registered FCM Token | `active = true`, `tok_len = 142`, `app = 0.15.0-lab` *(raw token never logged)* |
| Pre-Call State (`1002` offline) | `CallForegroundService` stopped, zero `1002` PJSIP contact in Asterisk, **`deep=IDLE`**, **`mWakefulness=Dozing`** |
| `DIAL_CLICK` → `CallHelperFCM: INCOMING_CALL` | **`4,831 ms`** *(includes Mac Chromium ICE gather + Google FCM cloud round-trip)* |
| `FCM wake` → `SIP REG -> REGISTERED` | **`767 ms`** |
| `FCM wake` → `INCOMING INVITE` | **`1,298 ms`** *(Asterisk 1 s `push_wakeup` poll loop)* |
| Android Core-Telecom Registration | **PASS** — `PhoneAccount: ComponentInfo{com.callhelper.wifiphone/com.callhelper.wifiphone}` (`isCoreTelecomAccount=true`, `SelfManaged`) |
| Mac (`1001`) WebRTC Telemetry | `ice=connected`, `codec=audio/opus`, `rtt=0 ms`, `jitter=2 ms`, **`loss=0%`**, `tx=300 (+250)`, `rx=267 (+240)` |
| Android (`1002`) `RTCStats` | `ice=connected`, `codec=audio/opus`, `tx=266`, `rx=293`, **`rtt=10.0 ms`** |
| PostgreSQL CDR Row | **`192 \| 1001 \| 1002 \| ROUTE_FREE_IP \| ROUTE_FREE_IP \| NULL \| ANSWERED \| 6 \| 0.0000`** |
| Secret & Token Leak Audit | `INTERNAL_API_TOKEN_LEAK_HITS=0`, `FCM_TOKEN_LEAK_HITS=0` |

### 15.3 Bugs Caught & Operational Notes
- **Asterisk 22 `JSON_DECODE()` boolean quirk:** `JSON_DECODE()` returns JSON `true` as `"1"` rather than `"true"`. Updated `extensions.conf` to accept `("${HAS_PUSH_TOKEN}" = "1" | "${HAS_PUSH_TOKEN}" = "true")`.
- **Android `androidx.fragment` lint check:** `firebase-messaging` transitively pulled an older `androidx.fragment` (< 1.3.0), triggering `InvalidFragmentVersionForActivityResult`. Fixed cleanly by pinning `androidx.fragment:fragment-ktx:1.8.6`.
- **Tailscale VPN + Strict Private DNS (`dns.adguard.com`):** On the test POCO F4 5G, combining Tailscale (`tun1` MagicDNS `100.100.100.100`) with Private DNS set to `hostname: dns.adguard.com` produced `PrivateDnsBroken`, causing `FirebaseInstallationsException: SERVICE_NOT_AVAILABLE`. Switching `private_dns_mode` to `opportunistic` restored DNS immediately (`firebaseinstallations.googleapis.com` `54.6 ms`, `0%` loss); the test script automatically restores `hostname: dns.adguard.com` in `finally`.
- **MIUI/HyperOS background guidance:** The app's **Background Ring Status** card surfaces `POST_NOTIFICATIONS`, `USE_FULL_SCREEN_INTENT`, and battery optimization status with direct Settings deep links plus a Xiaomi/POCO Autostart & "No restrictions" hint.
