# Document 02 — Telecommunications Technology Deep Research

- **Document ID:** `DOC-02` (`TELECOMMUNICATIONS_TECHNOLOGY_DEEP_RESEARCH.md`)
- **Stage:** Stage 2 / Gate 2 — Deep Technical Research (Domains A–G)
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

---

## Domain A — Telecommunications & Voice Architecture

- **Core Standards:** SIP (**RFC 3261**, 2002), SDP Offer/Answer (**RFC 3264 / RFC 4566**), SIP over WebSocket (**RFC 7118**, 2014), Path (**RFC 3327**), RTP/RTCP (**RFC 3550**), SRTP (**RFC 3711**), DTMF (**RFC 4733**), ENUM (**RFC 6116**, 2011), SHA-256 / SHA-512-256 Digest Auth (**RFC 8760**, 2020).
- **3GPP IMS & Handover Context:** IMS (**TS 23.228 / TS 24.229**), eSRVCC / IP-to-CS continuity (**TS 23.237**). Carrier VoWiFi achieves sub-second handover only because the operator owns both the ePDG/IMS core and the cellular RAN — an OTT/third-party platform does **not** have RAN handover hooks and must use B2BUA anchoring or dual-interface ICE instead.
- **RFC 8760 Digest Auth Reality (Verified in [EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)):**
  - `Asterisk 22.12.0` + `PJPROJECT 2.17` natively supports **`MD5`, `SHA-256`, and `SHA-512-256`** (`password_digest`, `supported_algorithms_uas`, `supported_algorithms_uac`) and explicitly marks `md5_cred` **`(deprecated)`**.
  - **Client Bottleneck:** `sip.js@0.21.2` hard-aborts non-MD5 challenges (`digest-authentication.js:41`), and `SipWssClient.kt` hardcodes MD5.
  - **Implication:** Upgrading SIP digest requires either moving away from client-facing SIP (Option B: JSON/WSS + server-side SIP) or adopting a modern SIP SDK (PJSIP 2.15.1+/Linphone) and updating/patching the web client.
- **Component Ownership Boundary:**
  - **Client:** Media capture/playback, AEC/NS, network observation, peer signing (offline), UI.
  - **Edge Proxy (Kamailio 6.1.6 + `rtpengine`):** TLS/WSS termination, edge sanitization, rate limiting/anti-flood, trunk dispatch.
  - **B2BUA / Media Server (Asterisk 22 / FreeSWITCH):** Registration, codec negotiation, DTMF interop, ARI Stasis bridge anchoring, CDR/CEL/LI anchor.
  - **Control Plane (FastAPI + PostgreSQL + Redis):** Identity, RBAC, Private ENUM, DID pooling, atomic budget reservations, audit events.
  - **Licensed Carrier (TSP / UL-VNO):** PSTN termination, valid E.164 CLI, eKYC/CAF, `112` PSAP routing.

---

## Domain B — WebRTC & Real-Time Media

- **Core Standards:** WebRTC Overview (**RFC 8825**), ICE (**RFC 8445**), Trickle ICE (**RFC 8838 / 8840**), STUN (**RFC 8489**), TURN (**RFC 8656**), DTLS-SRTP (**RFC 5763 / 5764**), Opus (**RFC 6716**, 2012 — in-band FEC, DTX, PLC, 6–64 kbps).
- **Direct P2P vs. Relay Reality:** Direct P2P fails deterministically across dual symmetric (Address/Port-Dependent) NATs (**RFC 4787**) and UDP-blocking enterprise firewalls.
- **Measured Lab Benchmarks:**
  - Opus measured `24.54 / 24.66 kbps` (`595.3 KB/min` bidirectional wire volume — **1.97× lighter than G.711**).
  - **Strict UDP-Blocked TURN-over-TLS ([EV-09](evidence/EV-09_exp4_turn_tls_only.txt)):** `turns:192.168.1.38:5349?transport=tcp` with `iceTransportPolicy="relay"` connected in **`127 ms`** (`TLSv1.3`, `TLS_AES_256_GCM_SHA384`), **`160/160` Opus pkts, `0` lost, `0 ms` jitter, `2 ms` RTT**. Production deployments should expose TURN/TLS on **TCP `:443`** so restrictive corporate proxies allow it.
- **Browser vs. Native Limits:** Browsers cannot bind sockets to specific OS interfaces, run raw UDP/multicast, or run background push-woken VoIP sockets reliably when closed. Native Android (`io.github.webrtc-sdk:android:150.7871.10`) exposes `NetworkMonitor`, `ConnectivityManagerDelegate`, `ContinualGatheringPolicy`, and `restartIce()` ([EV-10](evidence/EV-10_exp5_android_hw_and_webrtc_aar.txt)).

---

## Domain C — Offline Networking & Device-to-Device Matrix

| Technology | Platforms | Android API | HW Support (incl. `EV-10`) | Discovery Limit | Range / Throughput | Battery | Security Model | Internet Needed? | Live Voice Suit.? | Interop | Reg Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Wi-Fi Infra + mDNS/DNS-SD** (`RFC 6762/6763`) | Android, iOS, Linux, macOS | `NsdManager` (API 16+) | Universal | Blocked by AP isolation / inter-VLAN routing | 30–100 m / 50–500+ Mbps | Low–Med | Needs app-layer Ed25519-signed DTLS (`EXP-1`) | **No** (WAN-independent) | **Excellent** | **High** (Android+Desktop+LAN Web node) | Unlicensed ISM band |
| **On-Prem Mini-Node (Pi/LAN Server)** | Any IP device + **Web Browsers** | Standard HTTP/WSS | Ethernet/Wi-Fi AP | Needs static IP/mDNS/QR | Full LAN | Plugged in | TLS/mTLS + Ed25519 | **No** | **Excellent** | **Universal** | Unlicensed |
| **Wi-Fi Direct (`WifiP2pManager`)** | Android (no iOS interop) | API 14+ | **Present on POCO F4 5G (`EV-10`)** | OS pairing prompt; GO negotiation; may disrupt active Wi-Fi | 30–100 m / 20–100+ Mbps | Med–High | WPA2/WPA3 P2P + app Ed25519 | **No** | **Good (1-hop Android only)** | **Low** (Android-only) | Unlicensed ISM |
| **Wi-Fi Aware / NAN** | Android 8+ (limited HW) | `WifiAwareManager` (API 26+) | **ABSENT on POCO F4 5G (`EV-10`)!** | Chipset/driver dependent; unreliable on midrange phones | 30–80 m / 10–100+ Mbps | Low–Med | Pairwise PMK + app Ed25519 | **No** | **Good if HW supports (1-hop)** | **Very Low** (no iOS interop) | Unlicensed ISM |
| **Bluetooth Low Energy (BLE)** | Android, iOS, Desktop | API 21+ (Adv/GATT) | **Present (`EV-10`)** | Background scan throttling; `NEARBY_DEVICES` perm | 10–50 m / ~0.2–1.4 Mbps | Very Low | BLE bonding + app crypto | **No** | **Poor (discovery & text/small clips only)** | High (discovery) | Unlicensed ISM |
| **Bluetooth Classic (SCO/HFP)** | Android/iOS | Profile-locked | Present | OS locks HFP to headsets, not peer phone voice | ~10 m | Med | BT pairing | **No** | **Not viable for phone-to-phone calling** | Low | Unlicensed |
| **Multi-Hop Wi-Fi/BLE Mesh** | Custom apps | N/A natively | Fragmented | Severe churn & hidden-node contention | High latency, variable | High | Complex key routing | **No** | **NO — unsuitable for live voice** *(use async Opus clips!)* | Very Low | Unlicensed |
| **DTN Store-and-Forward Clips** | Android, BLE/Wi-Fi Direct | App-layer | Universal | Opportunistic sync | 6–12 kbps Opus voice notes (`~45–90 KB/min`) | Low | E2EE signed bundles | **No** | **N/A (Async — excellent for disaster!)** | High | Unlicensed |

---

## Domain D — Android & Mobile OS Capabilities

- **Call Framework:** Jetpack **`androidx.core:core-telecom:1.1.0`** (`CallsManager`) replaces legacy `ConnectionService` boilerplates on Android 8–16; registers calls natively (`dumpsys telecom`, Bluetooth/watch answer, audio focus). Currently only `DIRECTION_INCOMING` is wired (`DEF-22`).
- **Foreground Services (Android 14+):** Requires explicit `FOREGROUND_SERVICE_TYPE_PHONE_CALL` / `MICROPHONE` declarations (already present in `AndroidManifest.xml`).
- **Doze & OEM Process Killers:** Deep Doze + Xiaomi HyperOS/MIUI, Oppo ColorOS, Vivo FunTouch, Samsung OneUI terminate idle TCP/WSS sockets. Requires **FCM HTTP v1 data-only `HIGH`** (zero `notification` block) + OEM battery-exemption UX. **Observed pitfall:** Private DNS (`dns.adguard.com`) + Tailscale broke FCM (`PrivateDnsBroken`) in Phase 15.
- **Ed25519 Keystore Compatibility:** JCA `KeyPairGenerator.getInstance("Ed25519")` requires **API 33+ (Conscrypt)**; supporting `minSdk=26` requires **Google Tink / Lazysodium / BouncyCastle**, wrapping the private key with **`AndroidKeyStore` AES-256-GCM** (API 23+).
- **Custom SIP vs. Mature SDK:** Building RFC 3261/7118 by hand (`SipWssClient.kt`) creates recurring protocol debt (`DEF-06`). Prefer either a mature SDK (**PJSIP/PJSUA2**, **liblinphone** — watch GPLv2/v3 vs. commercial license!) or eliminating client-facing SIP via a lean JSON/WSS gateway (**Option B** / **LiveKit Option C**).

---

## Domain E — Network Engineering & Browser Reality

- **Multi-Network Android Observation:** `ConnectivityManager.NetworkCallback` (`onAvailable`, `onCapabilitiesChanged`, `NET_CAPABILITY_VALIDATED`, `onLost`) + `requestNetwork()` keeps secondary networks active. Verified in [EV-10](evidence/EV-10_exp5_android_hw_and_webrtc_aar.txt) that `io.github.webrtc-sdk:android:150.7871.10` contains `NetworkMonitorAutoDetect$ConnectivityManagerDelegate` and `PeerConnection$ContinualGatheringPolicy`. **Key caveat:** `Network.bindSocket()` routes *one socket* — true make-before-break still requires initializing `NetworkMonitor` with app context, `CHANGE_NETWORK_STATE`, and triggering `GATHER_CONTINUALLY` or explicit `restartIce()` SDP renegotiation.
- **Browser Offline Discovery Limitations (Chrome LNA Spec):**
  - **No raw UDP/multicast sockets** in standard JS.
  - WebRTC masks local private IPs with **randomized mDNS `.local` UUIDs**.
  - **Chrome Local Network Access (LNA)** gates requests crossing *Public → Local/Loopback* behind an explicit permission prompt ([Chrome Developers](https://developer.chrome.com/)), alongside OS-level "Local Network" prompts.
  - *Conclusion:* Zero-internet **browser** calling requires pointing at an explicit local LAN node URL/QR (`https://<lan-ip>`), never serverless JS discovery.

---

## Domain F — Security & Privacy

- **5-Layer Identity Separation:** Never collapse these into one token: *(1) User Authentication*, *(2) Device Identity*, *(3) Key Custody*, *(4) Account Recovery* (currently missing for SIM-less!), and *(5) Peer Verification* (online DB vs. offline Ed25519 signature over DTLS fingerprint).
- **No Custom Crypto:** Use Ed25519 (**RFC 8032**), AES-256-GCM, TLS 1.3, DTLS-SRTP, HMAC-SHA256.
- **E2EE vs. Hop Encryption:** DTLS-SRTP terminating at `asterisk-core` is **hop-by-hop encryption** (Asterisk decrypts media). True E2EE is possible on direct P2P calls using Ed25519-signed DTLS fingerprints ([EV-07](evidence/EV-07_exp1_signed_lan_webrtc.txt)) or **SFrame (RFC 9605)** on SFUs.

---

## Domain G — AI vs. Deterministic Control

| Task | Deterministic FSM / Stats | ML / AI | Verdict |
| --- | --- | --- | --- |
| Real-time path switching & ICE restart | `<50 ms` EWMA loss/RTT + hysteresis cooldowns | Unpredictable latency, hallucination risk | **Deterministic ONLY** |
| Pre-answer ENUM/cost routing | Explicit policy table + allowlist | Unnecessary opacity | **Deterministic ONLY** |
| Post-hoc toll-fraud & anomaly scoring | Threshold rules first | Isolation Forest / statistical anomaly at scale | **ML optional (offline only)** |
| Call-quality diagnostics summary | Direct `RTCStats` aggregation | Optional LLM UX summary for ops | **Non-critical tooling only** |

---

## Primary Sources
- IETF: RFC 3261, RFC 3264, RFC 3327, RFC 3550, RFC 3711, RFC 4733, RFC 4787, RFC 5763/5764, RFC 6116, RFC 6716, RFC 6762/6763, RFC 7118, RFC 8032, RFC 8445, RFC 8489, RFC 8656, RFC 8760, RFC 8825, RFC 9605 (`https://datatracker.ietf.org`).
- 3GPP: TS 23.228, TS 24.229, TS 23.237 (`https://www.3gpp.org`).
- Android Developers: `ConnectivityManager`, `Network.bindSocket`, `WifiAwareManager`, `WifiP2pManager`, `androidx.core:core-telecom` (`https://developer.android.com`).
- Chrome Platform: Local Network Access specification & mDNS ICE masking (`https://developer.chrome.com`, `https://chromestatus.com`).
- Asterisk 22 & PJProject 2.17: RFC 8760 Digest Auth, ARI Stasis Bridges (`https://docs.asterisk.org`) — live verified in [EV-01](evidence/EV-01_repo_baseline_and_inventory.txt) & [EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt).
