# Document 05 — Architecture Alternatives & Decisions (ADRs)

- **Document ID:** `DOC-05` (`ARCHITECTURE_ALTERNATIVES_AND_DECISIONS.md`)
- **Stage:** Stage 3 / Gate 3 — Technology Evaluation, Alternatives Scorecard & Formal ADRs
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

---

## 1. 14-Domain Technology Evaluation Matrix

| Domain | Selected Choice | Alternatives Evaluated | License | Maturity | Platform / Interop | Ops Complexity | Security | Cost (PoC / Prod) | Migration Effort |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **SIP Proxy & Edge** | **Kamailio 6.1.6** | OpenSIPS, HAProxy | GPLv2 | High | Standard SIP/TLS/WSS | Medium | High (`pike`, `EDGE_HARDEN`) | ₹0 / Low | Low (already deployed) |
| **PBX / Media Anchor** | **Asterisk 22.12.0 + ARI** | FreeSWITCH, LiveKit SIP, Janus | GPLv2 | High | SIP/WebRTC/Opus/PSTN, RFC 8760 ([EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)) | Medium | High (needs edge front) | ₹0 / Low | Low (proven in [EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt)) |
| **WebRTC Engine (Web)** | **Native Browser `RTCPeerConnection`** | Custom WASM | Standard | High | Universal Chrome/Safari/Firefox | Zero | DTLS-SRTP + Opus | ₹0 | Zero |
| **Android Signaling** | **Compact Signed JSON/WSS** *(Option B)* | Custom `SipWssClient.kt` (reject), PJSUA2 JNI, `liblinphone` | MIT/Apache (own) | New small protocol | Eliminates GPL JNI & `sip.js` MD5 lock | Low | High (TLS + JWT/Ed25519) | ₹0 | Medium (clean refactor) |
| **Android Media Engine** | **`io.github.webrtc-sdk:android:150.7871.10`** | LiveKit Android SDK, `liblinphone` | BSD | High | Ships `NetworkMonitor`, `ContinualGatheringPolicy` ([EV-10](evidence/EV-10_exp5_android_hw_and_webrtc_aar.txt)) | Low | DTLS-SRTP + HW AEC/NS | ₹0 | Zero (already integrated) |
| **Local Discovery** | **Android `NsdManager` (mDNS/DNS-SD) + Optional LAN Node** | Raw UDP multicast, JS mDNS (impossible) | OS API | High | Standard RFC 6762/6763; node serves browsers | Low | Needs Ed25519 sig (`EV-07`) | ₹0 / Tiny Pi optional | Medium |
| **D2D Transport** | **Infra Wi-Fi P2P → Wi-Fi Direct (1-hop R&D) → DTN Opus Clips** | Wi-Fi Aware (absent on POCO F4 5G `EV-10`), BLE voice, mesh | OS API | Mixed | Direct = Android-only; Infra = cross-OS | Low–Med | Ed25519 DTLS bind | ₹0 | Low (Infra first) |
| **Connectivity Monitor** | **`ConnectivityManager.NetworkCallback` + `RTCStats` EWMA** | Polling only, AI predictor (reject) | OS API | High | Native multi-network aware | Low | High (deterministic) | ₹0 | Low |
| **Call Orchestration** | **Asterisk 22 ARI Stasis + Python/FastAPI Orchestrator** | Dialplan-only, LiveKit Room API | GPLv2 / MIT | High | Control swap **`6.4 ms`** ([EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt)) | Medium | High | ₹0 | Medium |
| **Auth & Identity** | **Google Tink Ed25519 (API 26–36) + `AndroidKeyStore` + WebCrypto/`HttpOnly`** | JCA Ed25519 (crashes <API 33), SMS OTP (reject) | Apache 2.0 | High | Full Android 8–16 + modern Web | Low | High (5-layer model) | ₹0 | Low–Medium |
| **Primary Database** | **PostgreSQL 16 + Alembic** | SQLite (single-node), MySQL | PostgreSQL | High | ACID + `pg_advisory_xact_lock` ([EV-11](evidence/EV-11_exp6_atomic_pstn_budget.txt)) | Low | High | ₹0 / Low | Low (add Alembic) |
| **Rate Limit / Ephemeral State** | **Redis 7 (Lua sliding window)** | In-memory dicts (`DEF-04`), Postgres polling | BSD/RSAL | High | Multi-worker safe | Low | High | ₹0 / Low | Low |
| **Observability** | **Structured JSON logs + Prometheus/Grafana + Asterisk CEL** | Ad-hoc stdout logs | Apache 2.0 | High | Full CDR/CEL/QoE visibility | Low–Med | Redacted PII/secrets | ₹0 | Medium |
| **Deployment** | **Docker Compose (Dev/LAN) → Linux VPS + HA Kamailio/Caddy (Prod)** | Kubernetes (premature for MUP) | Apache 2.0 | High | Reproducible ARM64/x86_64 | Low | High | ₹0 / Modest VPS | Low |

---

## 2. Three-Architecture Comparative Scorecard (Grounded in `EV-01`–`EV-11`)

Scoring: **1 = poor, 5 = best** *(weighted toward reliability, zero-cost license clarity, offline unification, and continuity control)*.

| Criterion (Weight) | **Option A:** Kamailio + `rtpengine` + Asterisk + PJSIP/Linphone | **Option B (RECOMMENDED):** Unified JSON/WSS + Asterisk 22 ARI Core + Kamailio SIP Edge | **Option C:** LiveKit SFU/SIP + Asterisk Carrier Anchor |
| --- | :---: | :---: | :---: |
| Eliminates broken custom Android SIP (`DEF-06`) (×2) | 4 | **5** | **5** |
| Unifies Tier 1 LAN & Tier 2/3 signaling schema (×2) | 2 | **5** | 3 |
| Licensing cleanliness (no GPL app linkage) (×2) | 2 *(PJSIP/Linphone GPL/commercial)* | **5** | **5** *(Apache 2.0)* |
| Active-call continuity (`EV-08` ARI / room swap) (×2) | 3 | **5** | **5** |
| RFC 8760 / removes MD5 client lock (`EV-01`) (×1) | 4 *(needs `sip.js` patch)* | **5** *(SIP server-side only)* | **5** |
| Reuses existing Asterisk/Kamailio/Postgres lab (×2) | **5** | **5** | 2 |
| Multi-party video / SFU headroom (×1) | 1 | 2 | **5** |
| Standard SIP desk-phone interop (×1) | **5** | 4 *(via Kamailio gateway)* | 3 |
| **Weighted Total / 65** | **45 / 65** | **60 / 65** | **53 / 65** |

---

## 3. Formal Architecture Decision Records (`ADR-01`–`ADR-06`)

### ADR-01 — Adopt Unified Signed JSON/WSS Client Signaling with Asterisk 22 ARI Core & Kamailio SIP Edge *(Option B)*
- **Status:** Proposed (Pending Gate 3 Approval)
- **Why Necessary:** Custom `SipWssClient.kt` (`DEF-06`) is missing `CANCEL`, `REGISTER` refresh, `re-INVITE`, and `Record-Route`; `sip.js@0.21.2` hard-aborts RFC 8760 SHA-256 (`EV-01`); Asterisk `:8089` bypasses Kamailio (`DEF-17`).
- **Alternatives Considered:** Option A (heavy GPL/commercial JNI SIP libraries) and Option C (LiveKit full migration, losing direct telecom/ARI reuse).
- **Why Better:** One tiny JSON/WSS Offer/Answer/ICE-Restart/Telemetry schema serves Android, Web, Guest Links, **and** Offline LAN (just signed directly between peers!). SIP stays strictly server-side (Kamailio ↔ Asterisk ↔ Trunks/optional desk phones).
- **Limitations Remaining:** Third-party generic SIP clients (e.g., Linphone) connect via the optional secondary Kamailio SIP gateway rather than the primary JSON/WSS protocol.
- **Validation:** Gate 5 side-by-side Web + Android call, `CANCEL`, 10-min idle survival, and `restartIce()` suite.

### ADR-02 — Enforce 5-Layer Cryptographic Identity (Tink Ed25519 + `AndroidKeyStore` + WebCrypto/`HttpOnly`)
- **Status:** Proposed
- **Why Necessary:** Fixes `DEF-08` (API 26–32 JCA Ed25519 crash), `DEF-20` (`localStorage` JWT/privkey exposure), `DEF-21` (FCM wake-up JWT expiry), and missing SIM-less account recovery.
- **Alternatives:** Raising `minSdk=33` (excludes large Indian Android 10–12 base); SMS OTP (violates SIM-less requirement).
- **Why Better:** Google Tink (Apache 2.0) supports Ed25519 across API 26–36; private keys remain wrapped in `AndroidKeyStore` AES-256-GCM; Web JWT moves to `HttpOnly; Secure; SameSite=Strict` cookies; device-bound refresh tokens keep FCM wake-ups alive indefinitely without stale bearer tokens.
- **Limitations:** Recovery phrase/QR UX must be tested with real non-technical users.
- **Validation:** Android API 26–32 emulator test + XSS token-access check + FCM post-expiry wake-up test.

### ADR-03 — Harden Control Plane Durability (Alembic + Redis + Atomic Postgres Budget Reservations)
- **Status:** Proposed
- **Why Necessary:** Fixes `DEF-03` (`5/5` budget race in `EV-03`), `DEF-04` (multi-worker RL bypass in `EV-03`), `DEF-14` (no migrations), and stuck `ROUTED` CDRs on restart (`#210`).
- **Alternatives:** SQLite (no concurrency), pure in-memory limits (broken across workers).
- **Why Better:** Proven in **`EXP-6` (`EV-11`)** — `pg_advisory_xact_lock` + in-flight `ROUTED` reservations held `20` concurrent threads to `1/20` allowed (`0 s` overspend). Redis handles distributed sliding-window rate limits cleanly.
- **Limitations:** Adds one lightweight container (`redis:7-alpine`).
- **Validation:** Automated CI tests running 20-thread budget burst and multi-worker rate-limit probes.

### ADR-04 — Tiered, Cryptographically Authenticated Offline Architecture
- **Status:** Proposed
- **Why Necessary:** Fixes `DEF-10`, `DEF-11` (`ssl=False`), and `DEF-12` (unauthenticated `/signal/offer` proven in `EV-05`).
- **Alternatives:** Wi-Fi Aware as primary (impossible — **absent on POCO F4 5G per `EV-10`**); live multi-hop mesh voice (physics-infeasible); browser serverless multicast (blocked by browser sandbox & Chrome LNA).
- **Why Better:** **Tier 1A:** Android `NsdManager` + Ed25519-signed SDP/DTLS fingerprints (proven in **`EXP-1` / `EV-07`**, `36.4 ms`, 100% MITM/replay rejection) + optional Pi/Docker LAN node for AP-isolated enterprise Wi-Fi & browsers. **Tier 1B:** Android-only 1-hop Wi-Fi Direct R&D. **Tier 1C:** DTN compressed Opus clips.
- **Limitations:** Enterprise Wi-Fi AP isolation still needs IT config or the tiny local relay node.
- **Validation:** Gate 6 live 2-phone test on WAN-unplugged router + MITM tamper probe.

### ADR-05 — Strict-NAT Resilience via `turns:443/tcp` & Native `NetworkCallback` + `restartIce()`
- **Status:** Proposed
- **Why Necessary:** Fixes `DEF-07` (zero Android reconnect/ICE restart) and corporate UDP-blocking firewall drops.
- **Alternatives:** UDP-only STUN/TURN (fails behind strict firewalls).
- **Why Better:** **`EXP-4` (`EV-09`)** proved `turns:` TLSv1.3 relay works with `0` loss and `2 ms` RTT at `5349/tcp`; exposing it on TCP `:443` maximizes firewall traversal. Native `ConnectivityManager.NetworkCallback` paired with `webrtc-sdk:android:150.7871.10`'s `NetworkMonitor` + `ContinualGatheringPolicy` (`EV-10`) enables fast `IP→IP` recovery.
- **Limitations:** TURN egress incurs bandwidth cost in production; TCP introduces head-of-line blocking under heavy packet loss.
- **Validation:** Gate 5 `EXP-2` dual-interface Android test + UDP-blocked firewall `:443` test.

### ADR-06 — Strict Regulatory Ring-Fence (Phase A Zero-PSTN MUP vs. Phase B `G.S.R. 905(E)` Sandbox)
- **Status:** Proposed
- **Why Necessary:** Under **`G.S.R. 905(E)` (Oct 21, 2026)**, sandbox services cannot charge fees or be sold commercially; DoT Internet Telephony rules mandate no CLIR, mobile numbering, and Public IP CDRs (`DEF-18`).
- **Alternatives:** Prematurely launching consumer "free PSTN" (severe legal/financial exposure).
- **Why Better:** Ships **Phase A** (SIM-less facility/campus Wi-Fi + Offline LAN + 1-tap Guest Links) immediately with zero carrier licensing barrier while preparing **Phase B** cleanly under counsel review & UL-VNO MOU.
- **Limitations:** Phase A cannot call regular cellular phone numbers directly.
- **Validation:** Signed Indian telecom counsel memo before enabling `TRUNK_MODE=real_sip` on any external number.

---

## 4. Explicitly Rejected Alternatives
- Continuing to patch custom Kotlin `SipWssClient.kt` (endless RFC 3261 bug factory).
- Live full-duplex voice over multi-hop BLE/Wi-Fi ad-hoc mesh (physics/contention failure).
- Serverless browser-to-browser LAN discovery (blocked by JS sandbox & Chrome LNA).
- AI/ML inside real-time call-switching loops (latency/determinism risk).
- Unauthenticated or `ssl=False` offline LAN calling.
- Labeling a 4–8 s B2BUA bridge swap as "seamless handover."
- Claiming hop-by-hop B2BUA DTLS-SRTP is E2EE.
- Running commercial B2B cross-subsidy revenue inside a `G.S.R. 905(E)` sandbox.

---

## 5. Incremental Migration Strategy (Zero Big-Bang Rewrite)
1. **Preserve working assets:** Keep `postgres`, `kamailio`, `coturn`, `asterisk-core`, `asterisk-mock-carrier`, `asterisk-peer-voip`, guest-link DB model, and FCM data-only wake-up architecture.
2. **Co-exist during Gate 5:** Bring up the new JSON/WSS signaling gateway alongside existing SIP endpoints so `verify_phase1_sip.py` and existing desk-phone/Linphone tests remain green while Android & Web migrate.
3. **Retire legacy pieces only after parity:** Delete `SipWssClient.kt` and close external Asterisk `:8089` only after Gate 5 passes all Web + real Android regressions.
