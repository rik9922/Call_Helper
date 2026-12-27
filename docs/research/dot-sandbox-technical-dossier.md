# DoT Regulatory Sandbox Technical Dossier — Call_Helper SIM-less Wi-Fi Calling Platform

- **Date:** 2026-12-27
- **Regulatory Framework:** **Telecommunications (Regulatory Sandbox) Rules, 2026** *(notified by DoT on October 21, 2026 under Section 56 read with Section 27 of the Telecommunications Act, 2023)*
- **Track:** Regulatory Submission Dossier | Experimental Isolated Network Lab Evidence | Pre-Sandbox Hardened Candidate
- **Applicant Category (Target):** Eligible Indian startup / company / Indian national / DST-recognized R&D institution *(portal application fee: ₹10,000; initial validity: up to 24 months, extendable up to 12 months per review)*
- **Repository Baseline:** `Call_Helper` (`v0.4.5-hardened-lab` → `v0.15.0-fcm-deep-doze` → `6cf7b51` → **`v1.0.0-sandbox-candidate`**)

---

## 1. Executive Summary & Problem Statement

### 1.1 The Connectivity Gap
Across India, millions of Wi-Fi-only devices (secondary/retired smartphones, tablets, campus laptops, smart kiosks, and households in indoor cellular dead zones) cannot place or receive standard voice calls without an active paid SIM card. Simultaneously, pure OTT calling apps strand users in walled gardens—requiring both parties to install the same app and register via SMS OTP (impossible on SIM-less devices).

### 1.2 Proposed Innovation
**Call_Helper** demonstrates a **3-tier, SIM-less, Wi-Fi-first hybrid calling architecture** built entirely on open-source standards (SIP, Private ENUM, WebRTC DTLS-SRTP/Opus, TURN, Android `core-telecom`, and free-tier Firebase Spark FCM HTTP v1):
1. **Tier 1 (Zero-Internet Offline LAN):** Direct peer-to-peer encrypted voice over local Wi-Fi routers when WAN internet is down (disaster resilience, rural intranets, campuses).
2. **Tier 2 (Free IP / Private ENUM / 1-Tap Guest Links):** Zero-carrier-cost calling across registered SIM-less accounts, peered VoIP domains, and logged-out recipients via single-use browser links (`/c/<token>`).
3. **Tier 3 (Licensed Partner Wi-Fi-to-SIM Breakout + Seamless Auto-Failover):** Controlled fallback through an authorized **TSP / UL-VNO** interconnect strictly when IP endpoints are unreachable—never via grey-route termination or unauthorized SIM boxes.

### 1.3 Strict Anti-Toll-Bypass & Anti-SIM-Box Commitment
- Repository default is **`TRUNK_MODE=mock`** against an isolated container (`asterisk-mock-carrier`, numbers `+919999000001`–`+919999000005`). Zero unauthorized PSTN calls are placed.
- In any sandbox field trial, **every Tier 3 PSTN/mobile call** must egress exclusively through an authorized Indian licensed **UL-VNO / Access Service Provider** with verifiable E.164 Caller Line Identification (`P-Asserted-Identity`), mandatory subscriber eKYC, and dual-layer allowlist/budget guardrails (`control-api` HTTP `403` + Asterisk dialplan `sub-check-pstn-allowlist`, `L(max_call_seconds * 1000)` cutoff, `rtp_timeout=30`, and `PSTN_DAILY_BUDGET_MINUTES`).

---

## 2. Hardened Three-Tier + Push Wake-Up System Architecture

```mermaid
flowchart TD
    subgraph Devices["SIM-less Endpoints (Zero SMS OTP / Ed25519 + AndroidKeyStore)"]
        AND["Native Android APK (Kotlin + Compose + Core-Telecom)"]
        WEB["WebRTC Browser Dialer (Next.js + SIP.js)"]
        GUEST["Logged-Out Guest Browser (/c/token, 1-Tap)"]
    end

    subgraph Edge["Network & Signaling Edge (Hardened)"]
        PROXY["Next.js proxy.ts Allowlist + X-Proxy-Secret (/route/resolve, /push/* = 404)"]
        KAM["Kamailio 6.1 SIP Proxy + TLS/WSS (EDGE_HARDEN + pike/htable*)"]
        COTURN["Coturn 4.19 STUN/TURN (SSRF denied-peer-ip + Quotas)"]
    end

    subgraph Core["B2BUA Core & 3-Tier Control Plane"]
        AST["Asterisk 22 B2BUA (Auth Registrar, Reject-Only Trunk Context, Opus FEC, rtp_timeout=30)"]
        API["control-api FastAPI (Non-Root, Tier 1 Public RL | Tier 2 User JWT | Tier 3 X-Internal-Token)"]
        DB["PostgreSQL 16 (MD5 HA1 ps_auths, Subscribers, DID Pool, ENUM, Push Tokens, CDRs)"]
    end

    subgraph External["Optional Free Push & Pluggable Carrier"]
        FCM["Firebase Spark FCM HTTP v1 (Data-Only HIGH, TTL 25s)"]
        T3["Tier 3: real-pstn-trunk (Lab: mock / Sandbox: Licensed UL-VNO)"]
    end

    AND --> MODE{"Connectivity Check"}
    WEB --> MODE
    GUEST --> PROXY
    GUEST --> KAM

    MODE -->|"No WAN (Same Wi-Fi)"| T1["Tier 1: Offline LAN P2P (aiortc / Browser DTLS-SRTP Opus, INR 0.00/min)"]
    MODE -->|"Online (Wi-Fi / Tailscale WireGuard)"| PROXY
    MODE -->|"SIP / WSS / RTP"| KAM
    MODE -->|"Symmetric NAT Relay"| COTURN

    PROXY -->|"Tier 1 & Tier 2 Routes Only"| API
    KAM -->|"Flood-Checked SIP"| AST
    AST -->|"X-Internal-Token (CURLOPT httpheader)"| API
    API -->|"MD5 HA1 auth_type=md5 (0 Plaintext)"| DB

    API -->|"PUSH_PROVIDER=fcm (Deep-Doze Wake)"| FCM
    FCM -->|"onMessageReceived -> WSS REGISTER"| AND

    AST -->|"ROUTE_FREE_IP / ROUTE_GUEST_WEB_IP"| T2["Tier 2: Free IP / Peered VoIP (INR 0.00/min)"]
    AST -->|"IP Offline / 6s Timeout (sub-check-pstn-allowlist)"| T3
    AST -->|"Non-App E.164 -> Allowlist + L() + Budget Gate"| T3
    T3 -.->|"Denied (HTTP 403 / Hangup 21)"| BLK["ROUTE_BLOCKED_PSTN Audit CDR"]

    T2 --> CDR["PostgreSQL: call_detail_records (>= 1-Year Retention) + LI Anchor"]
    T3 --> CDR
    BLK --> CDR
```

### Security Trust-Tier Architecture (`control-api`)
- **Tier 1 — Public (Rate-Limited):** `/health`, `/api/v1/auth/login` (5 fails per `(account, IP)` **+** 30 fails/60s pure-IP burst ceiling), `/api/v1/auth/register` (invite-gated: `REGISTRATION_MODE=invite_only`, `MAX_SUBSCRIBERS=50`), `/api/v1/auth/ed25519/challenge` (uniform HTTP `200` for unknown/no-key accounts to prevent username enumeration), `/api/v1/auth/ed25519/verify`, `GET /api/v1/guest-links/{token}`, `POST /api/v1/guest-links/{token}/accept`.
- **Trusted-Proxy Client IP Enforcement:** `_client_ip()` ignores `X-Forwarded-For` completely unless the immediate peer is in `TRUSTED_PROXIES` **and** the request carries a valid `X-Proxy-Secret` (`hmac.compare_digest`), injected server-side by Next.js `src/proxy.ts` (which strips any client-supplied `x-forwarded-for` / `x-proxy-secret`).
- **Tier 2 — User JWT (Row-Scoped):** `/api/v1/cdrs*` (caller/callee scoped against cross-user IDOR), `/api/v1/numbers/*`, `/api/v1/devices/push-token*` (owner-locked), `POST /api/v1/guest-links`, `GET /api/v1/trunk/status`, `GET /api/v1/enum` (caller + `peered_voip` only).
- **Tier 3 — Internal Only (`X-Internal-Token` via `hmac.compare_digest`):** `/api/v1/route/resolve`, `/api/v1/cdrs/{failover,complete}`, `/api/v1/enum` POST, `/api/v1/numbers/pool/reclaim`, `/api/v1/guest-links/{cleanup,{token}/complete}`, `/api/v1/push/incoming-call`. All blocked (`404`) at the Next.js proxy.

### Kamailio & Asterisk Signaling Split (Double-Nonce & NAT Notes)
- **Authoritative Digest Auth at Asterisk:** Double-challenging SIP digest authentication at both Kamailio and Asterisk causes nonce-mismatch loops on unmodified SIP user agents. Therefore, **authoritative SIP digest auth remains at Asterisk** (the sole registrar). Unauthenticated Kamailio→Asterisk relay (`C1`) is closed by removing `ip` from Asterisk `endpoint_identifier_order=auth_username,username`, routing all trunk endpoints (`kamailio-trunk*`, `peer-voip-trunk*`) to reject-only `[from-trunk-reject]` / `[from-kamailio]` (`Hangup(21)`), enforcing `override_cli` ownership in `control-api/app/numbering.py`, and running Kamailio `EDGE_HARDEN` (`remove_hf_re("^X-CallHelper-")`, method allowlist, empty-`From` rejection).
- **Plaintext Ports & OrbStack NAT Caveat (`*`):** In hardened lab mode, plaintext ports `15060/udp` (Asterisk SIP), `5060/udp+tcp` (Kamailio SIP), and `8080/tcp` (Kamailio WS) bind strictly to `127.0.0.1` (LAN/Tailnet uses TLS `5061` and WSS `8443`/`8089`). Because macOS OrbStack NAT collapses external client IPs to `172.28.0.1`, Kamailio `pike` operates in alert-only mode (`PIKE_NAT_GATEWAY_ALERT`) for `172.28.0.1`/`127.0.0.1` to prevent self-DoS banning, while external non-NAT IPs still trigger 120s auto-bans. True per-client L3/L4 IP banning requires native Linux deployment.

---

## 3. Preliminary Offline / Isolated-Network Lab Testing Evidence (Phases 0–16)

All tests ran on a local ₹0 `linux/arm64` stack (macOS Apple Silicon + OrbStack) paired with a physical SIM-less **POCO F4 5G (`22021211RI`, Android 14, `gsm.sim.state=ABSENT,ABSENT`)**.

| Phase | Git Tag | Milestone / Verification Scope | Key Measured Lab Evidence |
| --- | --- | --- | --- |
| **Phases 0–4.5** | `v0.4.5-hardened-lab` | 7-container ARM64 core, PJSIP Realtime (`1004+`), `peer-voip` echo, Ed25519 UI | Opus **24.54 / 24.66 kbps** (`595.3 KB/min` wire, **1.97×** lighter than G.711); ICE restart **`992 ms`**; CDR `#53` (`ANSWERED`, `billsec=4`, `₹0.0000`) |
| **Phase 5A** | `v0.5.0-offline-lan` | Tier 1 zero-internet Offline LAN (`aiortc` + offline HTTPS UI) | Discovery **`51.0 ms`**, ICE/DTLS **`62.0 ms`**, `176/176` pkts (`0` lost, `peakRms=1688.12`); Browser↔Browser **`0 ms` RTT**, `0` external requests |
| **Phase 5B / 5B.1** | `v0.5.0-android-verified` | Real SIM-less Android hardware, Opus FEC, adaptive JB, `tos_audio=ef` | CDRs `#65–#68`: **`0%` loss** (`8–15 ms` RTT); Wi-Fi drop recovery **`10,236 ms`** across DHCP IP change; direct LAN P2P **`641 ms`** connect |
| **Phase 6** | `v0.6.0-auto-failover` | Automatic IP-to-SIM failover (`004_phase6_failover.sql`, ARI reachability) | Phase 16 re-run: Scenario A (`#200`, `ROUTE_FREE_IP`, `₹0.0000`); Scenario B (`#201`, **`failover_ms=13 ms`**, `ROUTE_FAILOVER_CARRIER`, `₹0.0292`, `0%` loss); Scenario C (`#202`, `ROUTE_MOCK_CARRIER`) |
| **Phase 7** | `v0.7.0-guest-links` | Zero-install 1-tap guest links (`/c/<token>`) + toll-fraud lock + auto-cleanup | Phase 16 re-run: `/c/<token>` load **`1,148 ms`**, 1-tap→connected **`8,823 ms`**, CDR `#203` (`ROUTE_GUEST_WEB_IP`, `6s`, `₹0.0000`), post-hangup **`HTTP 410 Gone`**, `0` stale `ps_*` rows |
| **Phase 8** | `v0.8.0-internet-turn` | `NETWORK_MODE=lan\|tailscale` + forced Coturn TURN relay | Phase 16 re-run: setup **`10,113 ms`**, `relay ↔ host` on both devices, **`0%` loss**, **`82` Coturn relay log lines** |
| **Phase 9** | `v0.9.0-pluggable-pstn` | Pluggable `TRUNK_MODE=mock\|real_sip` + guardrails | Allowlist `403`, daily budget breaker `403`, `L()` hard cutoff, `verify_pstn_trunk.py` PASS (`CA_BUNDLE=OK`) |
| **Phase 10** | `v0.10.0-android-apk` | Native Kotlin + Compose APK (`core-telecom`, WebRTC `150.7871.10`) | Locked (`Dozing`) → woke in **`579 ms`** *(prior `155 ms`)*; `WIFI_MODE_FULL_LOW_LATENCY` cut uplink loss to **`1.43%`** (`21.0 ms` RTT); CDR `#138` (`₹0.0000`) |
| **Phase 12 / 12.1** | `v0.12.0-security-hardened` | Full audit remediation: 3 trust tiers, IDOR fix, Coturn SSRF, real Conscrypt Ed25519 + Keystore AES-256-GCM, ESLint clean | Zero duplicate routes; `401` unauth / `403` cross-user CDR IDOR / `429` rate limit; `rtp_timeout=30`; `exported="false"`, `cleartextTrafficPermitted="false"`; `INTERNAL_API_TOKEN` silenced from Asterisk logs |
| **Phase 13** | `v0.13.0-cross-wifi-tailscale` | Unplugged cross-Wi-Fi validation (`10.212.7.35` ↔ `192.168.1.38` via Tailscale, zero USB / `adb reverse`) | Coturn 4.19 CGNAT precedence proven (`ALLOW 0x0108` for exact `EXTERNAL_MEDIA_IP`, `DENY 403` for `100.64.0.99`, `172.28.0.10`, `169.254.169.254`); Call A `#174–#176` (`0%` loss on Asterisk); Call B forced `relay` `#177` (`13s`, `₹0.0000`, `48` Coturn lines, `0` `403`s) |
| **Phase 14** | `v0.14.0-real-sim-validated` | ₹0 local `TRUNK_MODE=real_sip` loopback validation (masked target `+91XXXXXX0001` / `+91XXXXXX0002`, zero external signup) | Non-allowlisted `+91XXXXXX8877` / `+91XXXXXX0003` blocked (`403` / `#185–#186`); direct `ROUTE_REAL_PSTN` `#187` (`0%` loss, `6s`, `₹0.0350`); failover `#188` (`failover_ms=15 ms`, `real_pstn=true`, `6s`, `₹0.0350`, `daily_used_seconds=12`); live `L(15000)` cutoff `#189` auto-terminated at **`15,018 ms`** (`0 active channels`); `0` leaked tokens |
| **Phase 15** | `v0.15.0-fcm-deep-doze` | Free Firebase Spark (`$0/mo`, `call-helper-lab`) FCM HTTP v1 data-only Deep-Doze wake-up | `deep=IDLE`, `mWakefulness=Dozing`, `CallForegroundService` stopped → `DIAL_CLICK`→FCM **`4,831 ms`**, FCM→`SIP REGISTER` **`767 ms`**, FCM→`INVITE` **`1,298 ms`**, Opus **`0%` loss** (`10 ms` Android RTT), CDR `#192` (`ROUTE_FREE_IP`, `6s`, `₹0.0000`), **`0` FCM/internal token leaks** |
| **Phase 16** | `6cf7b51` *(baseline on `origin/main`)* | Pure-IP burst RL, MD5 `ps_auths` (`009`), Kamailio `pike`+`htable` anti-flood, CVE audit & full regression | **`30/30` control-api pytest PASS** (`31st` spray login → `429`); **`0` plaintext passwords in `ps_auths`** (`auth_type=md5`, `32`-char HA1); Kamailio flood probe: `SENT=120 REPLIES_200=76 DROPPED=44` (`PIKE_FLOOD_DETECTED`, 120s ban); `npm audit --omit=dev`: **`0` vulnerabilities**; `eslint`/`tsc` PASS; `verify_phase1_sip.py`, `webrtc-call-test.mjs` (7/7), Phases 6/7/8, `offline-lan`, `economics_model` (`6/6`), Android `lintDebug assembleDebug` ALL PASS |
| **Phase 17** | `v1.0.0-sandbox-candidate` | Deep-audit remediation: close `C1` unauth relay + CLI spoofing, `H1` spoof-proof XFF, `H2` OrbStack NAT-aware `pike`, `H3/M4` loopback-only plaintext ports + Asterisk `security.log`, `M1` `SIP_DERIVATION_KEY`, `M2` invite-only + cap, `M3` uniform Ed25519 challenge, `L2/L3/L5/L6` reproducible non-root prod image + `pip-audit` + security test script | **`C1` replay `INVITE nobody` → `SIP/2.0 403 Forbidden`** (`0` CDRs, `0` channels); **`H1` rotating XFF probes → `[401×5, 429×2]`** both direct `:8000` and proxied `:3000` (forged secret); **`H3/M4` `15060`/`5060`/`8080` bound to `127.0.0.1`**, LAN UDP probes `reply_received=False`; **`M1–M3` verified in `35/35` isolated `control-api-test` pytest**; **`L2/L3` `control-api` prod non-root (`UID=501`, no `pytest`), `google-services.json` `0600`**; **`L5` `pip-audit` `0` CVEs** (upgraded `cryptography==50.0.0` from `46.0.7`'s 7 advisories), **`npm audit --omit=dev` `0` vulns**; **full regressions PASS**: `verify_phase1_sip.py` (`4/4`), `verify_pstn_trunk.py`, `test_security_phase17.py`, `webrtc-call-test.mjs` (`7/7`), real POCO F4 5G Phases 6 (`failover_ms=14`), 7 (`HTTP 410`, `0` guest rows), 8 (`relay ↔ host`, `100` Coturn lines), APK direct Wi-Fi `8089` `Avail` (`205.9 ms`, zero `adb reverse`) |

---

## 4. Specific Time-Bound Regulatory Exemptions Requested (Case-by-Case)

Pursuant to the **Telecommunications (Regulatory Sandbox) Rules, 2026**, any sandbox filing requests **narrow, time-bound, partner-supervised exemptions** strictly for the trial cohort (e.g., 100–5,000 consenting users for 12–24 months):

| # | Exemption Requested | Scope & Technical Safeguard | Exit / Graduation Condition |
| --- | --- | --- | --- |
| **1** | **Controlled Dynamic Virtual DID Pooling (10:1–25:1)** | Allow a licensed NSO/UL-VNO partner to dynamically allocate/reclaim inactive virtual DIDs for closed-group sandbox users (`reclaim_idle_numbers()`). | Every DID lease/release timestamp is immutably logged with bound subscriber eKYC ID for full LEA traceability; reverts to static DIDs if directed by DoT. |
| **2** | **KYC-Decoupled Device Identity (No SMS OTP)** | Allow SIM-less devices to authenticate app sessions via **Ed25519 hardware-backed keys / passkeys** instead of SMS OTP—while **strictly requiring** DigiLocker / Aadhaar eKYC verification (via the licensed partner) before enabling any Tier 3 PSTN outbound permission. | Zero anonymous Tier 3 PSTN calls; Tier 1/2 closed-group testing remains strictly non-PSTN. |
| **3** | **Automatic IP-to-SIM Failover & B2BUA Mid-Call Continuity Pilot** | Permit controlled pre-answer failover (`ROUTE_FAILOVER_CARRIER`) and experimental B2BUA bridge handoff (`mid-call-continuity-spec.md`) between a user's Wi-Fi IP leg and their verified domestic SIM number through a single licensed partner interconnect. | No cross-operator grey-routing or unauthorized foreign VoIP termination; full split-CDR logging (`ip_billsec` vs. `carrier_billsec`). |

---

## 5. Mandatory Safety, Emergency Calling (`112`), Lawful Interception & Data Governance

- **Emergency Calling (`112`) Disclosure & Device Handoff:** Every onboarding/dialer screen discloses that SIM-less Wi-Fi calling is **not** a replacement for cellular emergency calling. On handsets with a cellular radio, `112`/`100`/`101`/`108` must immediately divert to the OS native emergency dialer. Production sandbox trials must route `112` via a licensed NSO's PSAP/ERSS gateway.
- **Lawful Interception (LI) & Immutable CDRs:** Asterisk 22 anchors all Tier 2/3 signaling and media (`direct_media=no`), supporting ETSI TS 102 232 / DoT LIM mirroring at the licensed partner PoI. `call_detail_records` logs route attempts, failovers, `billsec`, `estimated_cost_inr`, and `ROUTE_BLOCKED_PSTN` security events for **≥ 1-year post-sandbox retention** followed by certified deletion.
- **Cybersecurity & Anti-Abuse:**
  - `ps_auths` stores **only RFC 3261 MD5 HA1 hashes** (`password = NULL`), with dynamic/guest secrets derived via a dedicated **`SIP_DERIVATION_KEY`** (`v1`, isolated from `JWT_SECRET`). Note: RFC 3261 MD5 HA1 is password-equivalent (pass-the-hash) by protocol design, mitigated by enforcing TLS/WSS transport and loopback-only plaintext ports (`15060`, `5060`, `8080`).
  - Asterisk is the sole authoritative SIP digest registrar (`endpoint_identifier_order=auth_username,username`); trunk endpoints route to reject-only `[from-trunk-reject]` / `[from-kamailio]` (`Hangup(21)`), `override_cli` enforces `virtual_numbers` ownership, and Kamailio `EDGE_HARDEN` strips spoofed `X-CallHelper-*` / `X-Route-Path` headers.
  - Kamailio `pike` + `htable` enforces automatic 120s bans on external SIP signaling floods (`60 req / 2 s`) while alerting without self-DoS banning on the OrbStack NAT gateway (`172.28.0.1`) and loopback (`127.0.0.1`) in local dev.
  - `control-api` runs non-root from pinned dependencies (`cryptography==50.0.0`, `0` `pip-audit` CVEs), requires `X-Proxy-Secret` + `TRUSTED_PROXIES` before trusting `X-Forwarded-For`, gates self-registration behind `REGISTRATION_MODE=invite_only` + `MAX_SUBSCRIBERS=50`, and returns uniform HTTP `200` on `ed25519/challenge`.
  - Coturn 4.19 enforces `denied-peer-ip` SSRF blocking (loopback, `169.254.0.0/16`, internal Docker & CGNAT ranges), allowing only `asterisk-core` / exact `EXTERNAL_MEDIA_IP`.
  - Dual-layer PSTN allowlist (`control-api` HTTP `403` + Asterisk `sub-check-pstn-allowlist`), `L()` per-call cutoff, `rtp_timeout=30`, and daily budget breaker.
  - Guest links use 128-bit tokens, 10-min TTL, single-use `HTTP 410 Gone`, `[from-guest]` isolation, and auto-purge.

---

## 6. Unit-Economics Viability Summary (10,000 SIM-less MAU)

Reproducible model: [`docs/research/economics_model.py`](economics_model.py) (`6/6` pytest passing; report in [`docs/research/unit-economics-report.md`](unit-economics-report.md)):
- **Opus Efficiency:** `595.3 KB/min` bidirectional wire volume (`49.2%` savings vs. G.711); Tier 2 server + TURN egress = **`₹0.59/MAU/mo`** at 85% IP offload.
- **Dynamic DID Pooling (25:1 vs. 1:1):** **`₹1.00/MAU/mo`** vs. `₹25.00/MAU/mo` (**96% / ₹2,40,000/mo saving** per 10k MAU).
- **2026–2027 TRAI Ceiling Impact:** At `₹0.09/min` UL-VNO partner all-in (under TRAI's `₹0.06/min` carriage ceiling eff. Jan 1, 2027 + Bill-and-Keep), cost drops to **`₹7.14/MAU/mo`** — **2.8× lower** than retail SIP APIs (`₹20.19/MAU/mo`).
- **Break-Even Subsidy:** **`4.33%` B2B conversion** (`₹199/mo` gross / `₹165/mo` net margin; **1 B2B seat : 23.1 free MAU**) breaks even without ads — or **`0.69%` B2B** paired with `₹6/MAU/mo` opt-in ads.

---

## 7. Commercial & Legal Pre-Trial Readiness Checklist (Required Before External Users)

Before onboarding any external human user or enabling real domestic PSTN breakout:

- [ ] **DoT Regulatory Sandbox Application:** Incorporate eligible Indian entity (or partner with DST-recognized R&D institute / UL-VNO), submit portal application under **Telecommunications (Regulatory Sandbox) Rules, 2026**, and pay **₹10,000** processing fee.
- [ ] **Authorized Partner & Subscriber eKYC / CAF:** Execute MOU with a licensed **UL-VNO / Access Service Provider** for PoI, E.164 DID leasing, and mandatory DigiLocker / Aadhaar eKYC + Customer Acquisition Form (CAF) verification prior to granting any Tier 3 PSTN access.
- [ ] **Emergency `112` Disclosure & PSAP Handoff:** Implement mandatory in-app `112` disclaimer banner, native cellular emergency dialer bypass, and partner-managed ERSS/PSAP gateway routing for any real PSTN cohort.
- [ ] **Lawful Interception (LI) & ≥1-Year CDR Retention:** Provision DoT LIM / ETSI TS 102 232 tap interface at the partner PoI, harden PostgreSQL backups to immutable WORM storage (≥1 year post-trial retention), and define certified cryptographic erasure SOP.
- [ ] **DPDP Act 2023 Consent & Privacy Notice:** Publish plain-language multilingual consent flow covering metadata retention, push-token handling (Firebase Spark FCM data-only), no call recording by default, and instant account/token revocation.
- [ ] **Formal CERT-In Empanelled VAPT:** Complete independent web/API, SIP/RTP, Android APK, and cloud/VPS penetration testing (TLS pinning, production signing keystore, OAuth/JWT rotation, DDoS/TURN scaling) before public sandbox launch.
- [ ] **Production Infrastructure Separation & Edge Hardening (Linux VPS):** Move off local `mkcert` / Mac OrbStack to publicly trusted CA certificates, dedicated HSM/KMS secret storage (replacing `.env`), and HA Kamailio/Asterisk/Coturn clusters. On native Linux (eliminating OrbStack's `172.28.0.1` NAT collapse), enable full per-client `pike`/`fail2ban` banning on Asterisk `security.log` auth failures and place **Kamailio + `rtpengine` WSS fronting** in front of Asterisk to eliminate direct external Asterisk `:8089` exposure.

---

## 8. Primary References

- **Telecommunications Act, 2023 (Sections 27 & 56)** — DoT, Government of India (`https://dot.gov.in`)
- **Telecommunications (Regulatory Sandbox) Rules, 2026** — DoT Notification (October 21, 2026) (`https://dot.gov.in`)
- **TRAI Interconnection Usage Charges / Bill-and-Keep Regime** (`₹0.00` domestic MTC, eff. Jan 1, 2021) (`https://www.trai.gov.in`)
- **TRAI Interconnection Reforms / NLD Carriage Charge Ceiling** (`₹0.35 → ₹0.06/min`, Nov 30, 2026, eff. Jan 1, 2027) (`https://pib.gov.in`)
- **DoT Unified License — Virtual Network Operator (UL-VNO) Guidelines** (`https://dot.gov.in`)
- **Digital Personal Data Protection Act, 2023 (DPDP Act)** — MeitY, Government of India
- **IETF RFC 3261** (SIP), **RFC 3327** (`Path`), **RFC 3551** (RTP/G.711), **RFC 6116** (ENUM), **RFC 7118** (SIP over WebSocket), **RFC 8445** (ICE), **RFC 8656** (TURN) (`https://datatracker.ietf.org`)

---

## 9. Gates 4–10 Architecture & Verification Addendum (`2026-12-27`)

Following the Stage 1–3 architecture program, **Gates 4, 5, 6, 7, 8, and 10** were implemented and verified on macOS Apple Silicon (`linux/arm64`) plus a real SIM-less **POCO F4 5G** (`22021211RI`, Android 14). Full raw metrics are recorded in [gate10-validation-report.md](gate10-validation-report.md).

| Gate | Local Tag | Key Capabilities & Closures | Highlight Evidence |
|---|---|---|---|
| **Gate 4** | `v1.1.0-gate4-foundation` | Redis distributed rate limiting, Alembic migrations, Tink Ed25519 (API 26–36), `HttpOnly` cookie auth, advisory-lock PSTN budget | `0` CVEs, `20`-thread PSTN race `1/20` allowed (`0 s` overspend) |
| **Gate 5** | `v1.2.0-gate5-resilience` | Kamailio `:8443/ws` fronting (Asterisk `:8089` loopback-only), Caddy `:8444` JSON/WSS edge, `NetworkCallback` + `restartIce()`, Early `CANCEL` | `CANCEL` **`101 ms`**, `ICE_RESTART_COMPLETE` **`3,674 ms`** |
| **Gate 6** | `v1.3.0-gate6-offline-lan` | `NsdManager` mDNS/DNS-SD + Ed25519-signed SDP/DTLS fingerprint verifier, strict `mkcert` TLS (zero `ssl=False`) | Discovery `1,638 ms`, **8/8** HTTP `403` attacks rejected, direct Opus call `1,637 ms` |
| **Gate 7** | `v1.4.0-gate7-adaptive-fsm` | Deterministic EWMA Path-Selection FSM (`3 s` degrade / `15 s` upgrade hysteresis), silence guard, strict FIFO Android queue | `54` pytest pass; strict FIFO `path_transition_events`, `0` spurious recoveries |
| **Gate 8** | `v1.5.0-gate8-ari-rescue` | Production ARI Stasis Continuity Orchestrator (`DEF-13`), split-leg CEL/CDR billing, `formats="opus"`, `ContactStatusChange` tracking, honest `"Backup line connected"` UI | **10/10** stress (`avg 13.1 ms`); real POCO F4 permanent Wi-Fi kill rescued in **`2,941 ms` wall / `21 ms` swap**, `ip_webrtc ₹0.0000` + `pstn_fallback ₹0.0058`, `0` active channels |
| **Gate 10** | `v1.6.0-gate10-validation` | 50-concurrent-call load bench, Chaos Scenarios 14 & 15, Postgres `pg_dump`/restore drill, Linux HA deployment bundle (`infra/deploy-linux-ha/`) | **50/50** calls (`1,078.7 ms`, `100` ch), API `p95=47.6 ms`, DR **`9/9`** tables exact match (`701.4 ms`), Android PSS **`75.5 MiB`** |
| **Gate 9 Prep** | `v1.7.0-gate9-compliance-prep` | Software compliance controls (₹0 local): `DEF-18` `orig_public_ip`/`term_public_ip` logging, DoT `no CLIR` guard, `112` emergency intercept + native dialer handoff, DPDP Act 2023 consent/export APIs (`0007_gate9_compliance_prep`), SHA-256 WORM CDR CLI | **`60/60`** pytest pass; `DEF-18` live **`9/9`** new CDRs (`orig_public_ip`), `7/9` (`term_public_ip`); `112` UI banner disabled Call Now; `WORM_VERIFY_OK` (`263` records); Phase 5B **4/4** + Phase 14 **4/4** (`L(15000)` cutoff `15,026 ms`) |
| **Full Re-Verify + Compliance UI** | `v1.8.0-full-reverified` | Fixed ARI `Local/` `PJSIP_HEADER` log spam (`is_pjsip` guard), added Kamailio `wsactive` dead-WS `480` fast-fail, built `web-dialer` **Privacy & Compliance** tab (`ComplianceView.tsx`), fixed Android Chrome `requestSubmit()` in Phase 6/8 scripts, and re-verified **every** runnable phase/gate (Phases 1–17, Gates 4–10) | `control-api` **`60/60`**, econ **`6/6`**, `verify_phase1_sip` **`4/4`**, `webrtc-call-test` **`7/7`**, Phase 6 **`3/3`** (`15 ms`), Phase 7 (`632 ms`, `410`, purged), Phase 8 TURN (`relay ↔ host`, `53` Coturn lines), Gate 6 (`941 ms` disc / `1,658 ms` call), Phase 10 (`622 ms` wake), Gate 5/7 (`132 ms` / `3,710 ms`), Gate 8 live (`2,912 ms` / `20 ms`, CDR `417`), Gate 8 10-trial **`10/10`** (`avg 15.9 ms`, **`0`** PJSIP-header errs), Gate 10 **`50/50`** (`p95 47.0 ms`, DR **`9/9`** tables), Compliance UI **`4/4`** (`orig_ip_populated=20`) |

> **Gate 9 Commercial Interconnect Status (Externally Gated):** All *software* readiness controls above are complete and verified locally at ₹0 (`TRUNK_MODE=mock`). Live commercial PSTN/UL-VNO activation (`TRUNK_MODE=real_sip`) remains disabled by default pending written Indian telecom counsel sign-off, UL-VNO/NSO MOU or DoT Regulatory Sandbox (`G.S.R. 905(E)`) order, DigiLocker eKYC, and CERT-In VAPT.

