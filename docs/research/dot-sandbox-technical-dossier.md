# DoT Regulatory Sandbox Technical Dossier — Call_Helper SIM-less Wi-Fi Calling Platform

- **Date:** 2026-12-26
- **Regulatory Framework:** **Telecommunications (Regulatory Sandbox) Rules, 2026** *(notified by DoT on October 21, 2026 under Section 56 read with Section 27 of the Telecommunications Act, 2023)*
- **Track:** Regulatory Submission Dossier | Experimental Isolated Network Lab Evidence | Compliance Architecture
- **Applicant Category (Target):** Eligible Indian startup / company / Indian national / DST-recognized R&D institution *(portal application fee: ₹10,000; initial validity: up to 24 months, extendable up to 12 months per review)*
- **Repository Baseline:** `Call_Helper` (`v0.4.5-hardened-lab` → `v0.10.0-android-apk`)

---

## 1. Executive Summary & Problem Statement

### 1.1 The Connectivity Gap
Across India, millions of Wi-Fi-only devices (secondary/retired smartphones, tablets, campus laptops, smart kiosks, and households in indoor cellular dead zones) cannot place or receive standard voice calls without an active paid SIM card. Simultaneously, pure OTT calling apps strand users in walled gardens—requiring both parties to install the same app and register via SMS OTP (impossible on SIM-less devices).

### 1.2 Proposed Innovation
**Call_Helper** demonstrates a **3-tier, SIM-less, Wi-Fi-first hybrid calling architecture** built entirely on open-source standards (SIP, Private ENUM, WebRTC DTLS-SRTP/Opus, TURN, Android `core-telecom`):
1. **Tier 1 (Zero-Internet Offline LAN):** Direct peer-to-peer encrypted voice over local Wi-Fi routers when WAN internet is down (disaster resilience, rural intranets, campuses).
2. **Tier 2 (Free IP / Private ENUM / 1-Tap Guest Links):** Zero-carrier-cost calling across registered SIM-less accounts, peered VoIP domains, and logged-out recipients via single-use browser links (`/c/<token>`).
3. **Tier 3 (Licensed Partner Wi-Fi-to-SIM Breakout + Seamless Auto-Failover):** Controlled fallback through an authorized **TSP / UL-VNO** interconnect strictly when IP endpoints are unreachable—never via grey-route termination or unauthorized SIM boxes.

### 1.3 Strict Anti-Toll-Bypass & Anti-SIM-Box Commitment
- All local lab testing runs with **`TRUNK_MODE=mock`** against an isolated container (`asterisk-mock-carrier`, numbers `+919999000001`–`+919999000005`). Zero unauthorized PSTN calls are placed.
- In any sandbox field trial, **every Tier 3 PSTN/mobile call** must egress exclusively through an authorized Indian licensed **UL-VNO / Access Service Provider** with verifiable E.164 Caller Line Identification (`P-Asserted-Identity`), mandatory subscriber eKYC, and strict allowlist/budget guardrails (`PSTN_ALLOWLIST_CSV`, `L(180000)` cutoff, `PSTN_DAILY_BUDGET_MINUTES`).

---

## 2. Three-Tier + Automatic Failover System Architecture

```mermaid
flowchart TD
    subgraph Devices["SIM-less Endpoints (Zero SMS OTP / Ed25519 + Keystore)"]
        AND["Native Android APK (Kotlin + Compose + Core-Telecom)"]
        WEB["WebRTC Browser Dialer (Next.js + SIP.js)"]
        GUEST["Logged-Out Guest Browser (/c/token, 1-Tap)"]
    end

    AND --> MODE{"Connectivity & Target Check"}
    WEB --> MODE
    GUEST --> KAM

    MODE -->|"No WAN (Same Wi-Fi Router)"| T1["Tier 1: Offline LAN P2P (offline-lan/lan_peer.py)"]
    T1 --> T1M["UDP Multicast + Direct Host-Only DTLS-SRTP Opus (INR 0.00/min)"]

    MODE -->|"Online (Wi-Fi / Tailscale WireGuard)"| KAM["Kamailio 6.1 SIP Proxy + TLS/WSS Gateway"]
    KAM --> AST["Asterisk 22 B2BUA Core (direct_media=no, Opus FEC, JB Adaptive)"]
    AST --> API["control-api FastAPI (/api/v1/route/resolve + ARI)"]
    API --> DB["PostgreSQL 16 (Subscribers, DID Pool, ENUM, PJSIP Realtime, CDRs)"]

    API -->|"ENUM Match (local / peered_voip)"| T2["Tier 2: ROUTE_FREE_IP (INR 0.00/min)"]
    API -->|"Single-Use Guest Token (from-guest lock)"| TG["Tier 2: ROUTE_GUEST_WEB_IP (INR 0.00/min)"]
    API -->|"IP Offline / 6s No Answer + Fallback Set"| FO["Auto-Failover (10 ms): ROUTE_FAILOVER_CARRIER"]
    API -->|"Non-App E.164 + Guardrails Check"| GR{"Allowlist & Daily Budget Gate"}

    T2 --> COTURN["Coturn 4.19 STUN/TURN Relay (Strict symmetric NAT fallback)"]
    TG --> AST
    FO --> T3["Tier 3: Pluggable Outbound Trunk (Lab: mock / Sandbox: Licensed UL-VNO)"]
    GR -->|"Pass (TRUNK_MODE=real_sip)"| T3
    GR -->|"Denied (HTTP 403 / Hangup 21)"| BLK["ROUTE_BLOCKED_PSTN Audit CDR"]

    T2 --> CDR["PostgreSQL: call_detail_records (>= 1-Year Retention) + LI Anchor"]
    TG --> CDR
    FO --> CDR
    T3 --> CDR
    BLK --> CDR
```

### Architectural Highlights for Sandbox Review
- **Central B2BUA Anchor (`direct_media=no`):** Every Tier 2/3 call traverses Asterisk 22, enabling lawful interception mediation (via licensed partner), exact `billsec` CDR accounting, and future mid-call IP-to-cellular bridge continuity (`docs/research/mid-call-continuity-spec.md`).
- **RFC 7118 + RFC 8445 + RFC 8656 Traversal:** Native `mkcert` CA trust in local lab and Coturn TURN relay (`all` vs. `relay` tested live) ensure strict symmetric NAT networks still carry DTLS-SRTP Opus audio.
- **Zero-Trust Ephemeral Guest Isolation:** `/c/<token>` guest endpoints execute inside Asterisk's isolated `[from-guest]` context and are database-locked strictly to the link creator (`ROUTE_GUEST_DENIED` on any PSTN/carrier dial attempt).

---

## 3. Preliminary Offline / Isolated-Network Lab Testing Evidence (Phases 0–10)

Under the **Telecommunications (Regulatory Sandbox) Rules, 2026**, applicants must submit preliminary laboratory / experimental isolated network trial results. All tests below ran on a local ₹0 `linux/arm64` stack (macOS Apple Silicon + OrbStack) paired with a physical SIM-less **POCO F4 5G (`22021211RI`, Android 14, `gsm.sim.state=ABSENT,ABSENT`)**.

| Phase | Git Tag | Milestone / Verification Scope | Key Measured Lab Evidence |
| --- | --- | --- | --- |
| **Phase 0–4.5** | `v0.4.5-hardened-lab` | 7-container ARM64 telephony core, PostgreSQL PJSIP Realtime (`1004+` zero-restart), `peer-voip` echo, Ed25519 UI | Opus **24.54 / 24.66 kbps** payload (`595.3 KB/min` wire, **1.97×** lighter than G.711); ICE restart **`992 ms`**; `billsec` fix CDR **`#53`** (`ANSWERED`, `billsec=4`, `₹0.0000`) |
| **Phase 5A** | `v0.5.0-offline-lan` | Tier 1 zero-internet Offline LAN (`aiortc` + self-contained HTTPS UI) | CLI discovery **`51.1 ms`**, ICE/DTLS **`56.9 ms`**, `176/176` pkts (`0%` loss, `peakRms=1688.12`); Browser↔Browser **`0 ms` RTT**, `0` external requests, `0` console errors |
| **Phase 5B / 5B.1** | `v0.5.0-android-verified` | Real SIM-less Android hardware validation, Opus FEC (`useinbandfec=1`), `JITTERBUFFER(adaptive)=200,1000,40`, `tos_audio=ef` | Clean run CDRs **`#65–#68`**: **`0%` loss** across all 4 tests (`8–15 ms` RTT); Wi-Fi drop recovery **`10,236 ms`** across DHCP IP change (`192.168.1.42 → 192.168.1.37`, `iceRestarts=1`); direct Android↔Mac LAN P2P UI **`641 ms` connect**, `158/158` pkts (`0` lost on `aiortc`); `0` stuck `ROUTED` rows |
| **Phase 6** | `v0.6.0-auto-failover` | Seamless automatic IP-to-SIM failover (`004_phase6_failover.sql`, ARI reachability, 6 s ring timeout) | Scenario A (`#76`): `ROUTE_FREE_IP`, `₹0.0000`; Scenario B (`#77`): receiver Wi-Fi off → **auto-switched in `failover_ms=10 ms`** (`IP_OFFLINE_UNAVAILABLE`, `ROUTE_FAILOVER_CARRIER`, `ANSWERED`, `billsec=5`, `₹0.0292`, zero caller hangup); Scenario C (`#78`): direct `ROUTE_MOCK_CARRIER` |
| **Phase 7** | `v0.7.0-guest-links` | Zero-install 1-tap WebRTC guest call links (`/c/<token>`) + toll-fraud lock + auto-cleanup | Logged-out Android loaded `/c/<token>` in **`888 ms`**; 1-tap → `ESTABLISHED` in **`8,369 ms`**; CDR **`#85`**: `ROUTE_GUEST_WEB_IP`, `ANSWERED`, `billsec=6`, `₹0.0000`; post-hangup **`HTTP 410 Gone`**, `ps_endpoints=0 / ps_auths=0 / ps_aors=0` |
| **Phase 8** | `v0.8.0-internet-turn` | Dual-network `NETWORK_MODE=lan\|tailscale` profile + forced Coturn TURN relay (`iceTransportPolicy="relay"`) | Setup **`6,549 ms`**, active `relay ↔ host` on both devices; Mac `rtt=1 ms / loss=0%`, Android `rtt=39 ms / jitter=19 ms / loss=0%`; Coturn verified **`32` log lines** (`ALLOCATE`, `CHANNEL_BIND`, Mac `rp=322 / 28,445 B`, Android `rp=297 / 29,705 B`); `kamailio -c` ok |
| **Phase 9** | `v0.9.0-pluggable-pstn` | Pluggable `TRUNK_MODE=mock\|real_sip` connector + allowlist, daily budget circuit breaker & `L()` cutoff | `verify_pstn_trunk.py` PASS (`CA_BUNDLE=OK`); **`13/13` pytest PASS** (non-allowlisted `403`, budget breaker `403`, allowlisted `ROUTE_REAL_PSTN`); full 7-step `webrtc-call-test.mjs` PASS (`0` console errors) |
| **Phase 10** | `v0.10.0-android-apk` | Runnable native Kotlin + Jetpack Compose APK (`com.callhelper.wifiphone`, Core-Telecom `1.1.0`, WebRTC `150.7871.10`) | Built in **`10 s`** (`62 MB`); direct Wi-Fi reg (**zero `adb reverse`**, `38.283 ms` RTT); locked (`Dozing`) → woke in **`579 ms`** *(prior `155 ms`)*; `dumpsys telecom`: `state=RINGING, voip=true, isCoreTelecomAccount=true`; **`WIFI_MODE_FULL_LOW_LATENCY`** cut uplink loss to **`1.43%`** (`21.0 ms` RTT); CDR **`#138`** (`ANSWERED`, `billsec=6`, `₹0.0000`) |

> **Radio Power-Save Finding (Lab Transparency):** During Phase 5B/6/7 browser Chrome tests on 2.4 GHz Wi-Fi (`RITIK111-2.4G`), Android's DTIM power-save (`mSuspendOptimizationsEnabled=true`) caused intermittent `~21–22%` uplink burst loss (with `0%` on downlink and `0` host/Docker UDP buffer errors). In Phase 10, acquiring `WifiManager.WIFI_MODE_FULL_LOW_LATENCY` inside the native Android APK reduced uplink loss to **`1.43%`**.

---

## 4. Specific Time-Bound Regulatory Exemptions Requested (Case-by-Case)

Pursuant to the **Telecommunications (Regulatory Sandbox) Rules, 2026**, exemptions are **not** blanket relaxations. Any sandbox application based on Call_Helper should request **narrow, time-bound, partner-supervised exemptions** strictly for the trial cohort (e.g., 100–5,000 consenting test users for 12–24 months):

| # | Exemption Requested | Scope & Technical Safeguard | Exit / Graduation Condition |
| --- | --- | --- | --- |
| **1** | **Controlled Dynamic Virtual DID Pooling (10:1–25:1)** | Allow a licensed NSO/UL-VNO partner to dynamically allocate/reclaim inactive virtual DIDs for closed-group sandbox users (`reclaim_idle_numbers()`), rather than permanent 1:1 static assignment. | Every DID lease/release timestamp is immutably logged with bound subscriber eKYC ID for full LEA traceability; reverts to static DIDs if directed by DoT. |
| **2** | **KYC-Decoupled Device Identity (No SMS OTP)** | Allow SIM-less devices to authenticate app sessions via **Ed25519 hardware-backed keys / passkeys** instead of SMS OTP—while **strictly requiring** DigiLocker / Aadhaar eKYC verification (via the licensed partner) before enabling any Tier 3 PSTN outbound permission. | Zero anonymous Tier 3 PSTN calls; Tier 1/2 closed-group lab testing remains strictly non-PSTN. |
| **3** | **Automatic IP-to-SIM Failover & B2BUA Mid-Call Continuity Pilot** | Permit controlled pre-answer failover (`ROUTE_FAILOVER_CARRIER`) and experimental B2BUA bridge handoff (`mid-call-continuity-spec.md`) between a user's Wi-Fi IP leg and their verified domestic SIM number through a single licensed partner interconnect. | No cross-operator grey-routing or unauthorized foreign VoIP termination; full split-CDR logging (`ip_billsec` vs. `carrier_billsec`). |

---

## 5. Mandatory Safety, Emergency Calling (112), Lawful Interception & Data Governance

### 5.1 Emergency Calling (`112`) Disclosure & Handling
- **Explicit User Disclosure:** Every onboarding screen, web dialer banner, and native APK notice must clearly state: *"SIM-less Wi-Fi calling is not a substitute for cellular emergency calling. Dialing **112** requires either an active cellular SIM/network or a licensed Access Service Provider's PSAP location-routed emergency interconnect."*
- **Device-Level Handoff:** On handsets with a physical/eSIM radio present (even without an active calling plan), `112` / `100` / `101` / `108` must immediately divert to the OS native emergency cellular dialer (`Intent.ACTION_CALL_PRIVILEGED` / system emergency path) and never enter the VoIP queue.
- **No Unverified PSTN Routing:** In `TRUNK_MODE=real_sip`, emergency numbers must never be blocked or dropped silently by `PSTN_ALLOWLIST_CSV` during a real deployment; production sandbox trials with a licensed NSO must route `112` through the NSO's compliant ERSS/PSAP gateway.

### 5.2 Lawful Interception (LI) & Immutable CDR Auditability
- **LI Mediation Readiness:** Because Asterisk 22 anchors signaling and media centrally (`direct_media=no`), lawful interception mirroring (Call Content + Call Related Information) can be integrated cleanly at the **licensed NSO/UL-VNO Point of Interconnect (PoI)** using standard ETSI TS 102 232 / DoT LIM interfaces.
- **Complete CDR Schema (`call_detail_records`):** Logs `call_id`, `caller_account`, `caller_cli`, `callee_raw`, `callee_normalized`, `attempted_route`, `final_route`, `failover_reason`, `failover_ms`, `sip_target`, `disposition`, `duration_sec`, `billsec`, `cost_per_min_inr`, `estimated_cost_inr`, `started_at`, `ended_at`, and JSONB `metadata` (including `ROUTE_BLOCKED_PSTN` security events).
- **Retention & Post-Sandbox Deletion (2026 Rules):** Testing logs and CDRs are structured for **≥ 1 year post-sandbox retention** (DoT Regulatory Sandbox Rules, 2026 mandate) in append-only/backed-up PostgreSQL storage, followed by **certified cryptographic deletion** of sensitive personal data upon expiry.

### 5.3 Anti-Abuse, Cyber Security & User Consent
- **Guest Link Hardening:** 128-bit random URL-safe tokens, 10-min TTL, single-use (`HTTP 410 Gone`), sliding-window rate limit (`HTTP 429`), isolated `[from-guest]` context locked solely to `creator_account`, and automatic purge from `ps_endpoints`/`ps_auths`/`ps_aors`.
- **Cost & Abuse Circuit Breakers:** `PSTN_ALLOWLIST_CSV` (`HTTP 403` + `ROUTE_BLOCKED_PSTN`), hard `L(180000)` 3-minute per-call cutoff, and daily PostgreSQL `billsec` budget limit (`PSTN_DAILY_BUDGET_MINUTES`).
- **Explicit Consent & DPDP Act 2023 Alignment:** Written/digital opt-in consent from every sandbox participant disclosing data processed, call metadata retention period, recording status (none by default), and revocation/exit procedure.

---

## 6. Unit-Economics Viability Summary (10,000 SIM-less MAU)

Full reproducible model & tests live in [`docs/research/economics_model.py`](economics_model.py) and [`docs/research/test_economics_model.py`](test_economics_model.py) (`6/6` pytest passing), with exported tables in [`docs/research/unit-economics-report.md`](unit-economics-report.md):

- **Opus Efficiency:** `595.3 KB/min` bidirectional wire volume (`49.2%` bandwidth savings vs. G.711 PCMU). At 85% IP offload, 2.17M Tier 2 min/mo consumes `1,476.6 GiB/mo` = **`₹5,906.58/mo`** (`₹0.59/MAU/mo`) self-hosted at `₹4.00/GiB`.
- **Dynamic DID Pooling (25:1 vs. 1:1):** Drops virtual DID cost per 10,000 MAU from **`₹2,50,000/mo`** (`₹25.00/MAU`) to **`₹10,000/mo`** (`₹1.00/MAU`) — a **`₹2,40,000/mo` (96%) saving**.
- **2026–2027 Regulatory Tailwind:** Under TRAI's November 30, 2026 amendment cutting domestic NLD carriage ceilings from `₹0.35/min` to **`₹0.06/min`** (effective January 1, 2027) alongside Bill-and-Keep (`₹0.00` MTC), a **UL-VNO partner (`₹0.09/min` all-in)** at 85% IP offload + 25:1 pooling brings total cost down to **`₹7.14/MAU/mo`** — **2.8× lower** than retail SIP APIs (`₹20.19/MAU/mo`).
- **Self-Sustaining Free Tier:** At `₹7.14/MAU/mo`, just **`4.33%` B2B conversion** (`₹199/mo` gross / `₹165/mo` net margin; **1 paying business seat subsidizes `23.1` free SIM-less users**) breaks even without ads—or **`0.69%` B2B conversion** when paired with `₹6/MAU/mo` opt-in ads.

---

## 7. Transition Roadmap: Local Lab → DoT Sandbox → Commercial UL-VNO

1. **Stage A (Complete — Current):** Local ₹0 isolated lab verified (`v0.4.5`–`v0.10.0`), zero PSTN breakout, full automated test evidence.
2. **Stage B (Pre-Application Prep):** Incorporate eligible Indian entity (or partner with DST-recognized R&D institute / existing UL-VNO), execute MOU with a licensed NSO for PoI/LI/112 emergency routing, run unplugged cross-Wi-Fi Tailscale field test (`infra/scripts/setup-tailscale.sh` + `cross_wifi_diagnostics.py`).
3. **Stage C (DoT Sandbox Portal Filing):** Submit Form + preliminary lab evidence (Section 3), architecture & exemption schedule (Sections 2 & 4), DPDP/LI/112 plan (Section 5), unit economics (Section 6), and ₹10,000 processing fee.
4. **Stage D (Controlled Live Trial, 12–24 Months):** Onboard consenting eKYC-verified test cohort, integrate Firebase Spark FCM data-only wake-up (`FcmWakeupHook`), enable audited `TRUNK_MODE=real_sip` strictly via licensed partner PoI, and monitor CDR/QoS/compliance dashboards for DoT Governance Committee reviews.

---

## 8. Primary References

- **Telecommunications Act, 2023 (Sections 27 & 56)** — Government of India Gazette / DoT (`https://dot.gov.in`)
- **Telecommunications (Regulatory Sandbox) Rules, 2026** — DoT Notification (October 21, 2026) (`https://dot.gov.in`)
- **TRAI Interconnection Usage Charges / Bill-and-Keep Regime** (`₹0.00` domestic MTC, eff. Jan 1, 2021) (`https://www.trai.gov.in`)
- **TRAI Interconnection Reforms / NLD Carriage Charge Ceiling** (`₹0.35 → ₹0.06/min`, announced Nov 30, 2026, eff. Jan 1, 2027) (`https://pib.gov.in`)
- **DoT Unified License — Virtual Network Operator (UL-VNO) Guidelines** (`https://dot.gov.in`)
- **Digital Personal Data Protection Act, 2023 (DPDP Act)** — MeitY, Government of India
- **IETF RFC 3261** (SIP), **RFC 3327** (`Path`), **RFC 3551** (RTP/G.711), **RFC 6116** (ENUM), **RFC 7118** (SIP over WebSocket), **RFC 8445** (ICE), **RFC 8656** (TURN) (`https://datatracker.ietf.org`)
