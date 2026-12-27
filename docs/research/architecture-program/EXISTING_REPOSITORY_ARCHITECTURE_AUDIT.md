# Document 02 — Existing Repository Architecture Audit

- **Document ID:** `DOC-02` (`EXISTING_REPOSITORY_ARCHITECTURE_AUDIT.md`)
- **Stage:** Stage 1 — Independent Source-Level & Non-Destructive Runtime Audit
- **Repository:** `https://github.com/rik9922/Call_Helper`
- **Branch / HEAD:** `main` @ **`561148a`** (`561148ac5bdb6ada951fc4825768ce53974f252a`, tag `v1.0.0-sandbox-candidate`)
- **Delta vs. Previously Audited Commit (`561148a`):** **`0` commits / clean working tree prior to Stage 1 docs** (verified in [EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)).
- **Audit Date:** 2026-12-27

> **Severity Definitions:**
> - **Critical:** Unauthenticated remote takeover, arbitrary toll fraud, or full compromise of secret/trust boundaries.
> - **High:** Cross-account data leak, broken core calling/lifecycle guarantee, race allowing financial overspend, MITM/spoofing in offline mode, or crash on declared `minSdk`.
> - **Medium:** Broken UI↔API contract, multi-worker bypass, non-reproducible build/migration gap, or missing CI.
> - **Low:** Stale documentation, missing outbound polish, or hygiene debt.
> - **Info:** Verified protocol/architecture constraint or non-defect observation.

---

## 1. Repository Baseline & Inventory

- **Tracked files (`157` total):** `.` (`3`), `.agents` (`5`), `control-api` (`20`), `docs` (`9`), `infra` (`51`), `mobile-app` (`31`), `offline-lan` (`3`), `web-dialer` (`35`) — see [EV-01](evidence/EV-01_repo_baseline_and_inventory.txt).
- **CI/CD:** **None** (`.github/workflows` does not exist).
- **Runtime stack (7 healthy `linux/arm64` Docker containers + host services):**
  - `postgres:16-alpine` (`127.0.0.1:5432`)
  - `infra-control-api` — Python `3.12`, FastAPI `0.168.5`, Pydantic `2.14.4`, `psycopg 3.3.11`, `cryptography 50.0.0`, `PyJWT 2.15.1`, `uvicorn 0.58.0` (`127.0.0.1:8000`, non-root `UID=501`)
  - `infra-asterisk-core` — **`Asterisk 22.12.0`** + **`PJPROJECT 2.17`** (`127.0.0.1:8088` ARI, `0.0.0.0:8089` WSS, `127.0.0.1:15060/udp`, RTP `10000-10099/udp`)
  - `ghcr.io/kamailio/kamailio:6.1.6-trixie` (`127.0.0.1:5060/udp+tcp`, `127.0.0.1:8080/tcp`, `0.0.0.0:5061/tcp`, `0.0.0.0:8443/tcp`)
  - `andrius/asterisk:22.12.0_debian-trixie` × 2 (`asterisk-mock-carrier` `127.0.0.1:25060/udp`, `asterisk-peer-voip` `127.0.0.1:26060/udp`)
  - `coturn/coturn:4.19.2-debian` (`3478/udp+tcp`, `5349/tcp`, relay `49160-49200/udp`)
  - `web-dialer` — Next.js `16.5.3`, React `19.3.1`, Tailwind `4.3.3`, `sip.js ^0.21.2`, Playwright `^1.66.1` (host `https://localhost:3000` dev server)
  - `mobile-app/android` — Kotlin + Jetpack Compose BOM `2025.02.00`, `minSdk=26`, `targetSdk=34`, `compileSdk=36`, `androidx.core:core-telecom:1.1.0`, `io.github.webrtc-sdk:android:150.7871.10`, `okhttp:4.12.0`, `firebase-bom:33.10.0`
  - `offline-lan/` — Standalone Python `lan_peer.py` (`aiortc`, `aiohttp`) + `test_lan_webrtc.mjs`
- **Database init scripts (`infra/postgres/init/`):** `001_schema.sql` through `009_phase16_md5_sip_auth.sql` (no migration runner / no `schema_migrations` table).
- **Test locations:** `control-api/tests/` (`35` pytest tests), `docs/research/test_economics_model.py` (`6` tests), `infra/scripts/verify_*.py` & `test_security_phase17.py`, `offline-lan/test_lan_webrtc.mjs`, `web-dialer/scripts/*.mjs`, `mobile-app/scripts/*.mjs`.

---

## 2. Subsystem Architecture Reconstruction

1. **Control API (`control-api/app/`):**
   - `main.py` (1,259 lines): FastAPI entrypoint, 3 trust tiers (Public RL, User JWT, `X-Internal-Token`), trusted-proxy `_client_ip()`, invite-gated `/auth/register`, uniform `/auth/ed25519/challenge`, `/numbers/*`, `/enum`, `/trunk/status`, `/route/preview`, `/route/resolve`, `/cdrs/*`, `/guest-links/*`, `/devices/push-token*`, `/push/incoming-call`.
   - `numbering.py`: E.164 normalization, `resolve_caller_cli()` ownership validation (Phase 17), ENUM sync, atomic `reclaim_idle_numbers()`.
   - `router_logic.py`: Guest lock (`ROUTE_GUEST_WEB_IP`), Private ENUM lookup, Asterisk ARI contact reachability check, `real_sip` allowlist + daily budget check (non-atomic — `DEF-03`), FCM token lookup.
   - `security.py`: Argon2/scrypt/password check (or PBKDF2), JWT issue/verify, `compute_sip_md5_cred()`, `derive_sip_password()` (`SIP_DERIVATION_KEY` + `SIP_KEY_VERSION`), in-memory `AuthFailureRateLimiter` & `RequestRateLimiter` (`DEF-04`).
   - `guest_links.py`: 128-bit URL-safe tokens, 10-min TTL, ephemeral `guest_<shortid>` PJSIP Realtime provisioning (`ps_endpoints`/`ps_auths`/`ps_aors`), `cleanup_expired_guest_links()`, `complete_guest_link()`, in-memory `SlidingWindowRateLimiter` (`DEF-04`).
   - *Push notification module:* Located inline in `main.py` / helper (note `control-api/app/push_fcm.py` does not exist — earlier path assumption checked and corrected).
2. **Android App (`mobile-app/android/app/src/main/java/com/callhelper/wifiphone/` — 13 `.kt` files):**
   - `CallHelperApp.kt`, `MainActivity.kt`, `IncomingCallActivity.kt` (`exported="false"`, `showWhenLocked`, `turnScreenOn`).
   - `ControlApiClient.kt`: OkHttp client hitting `https://<serverHost>:3000/api/v1/*` with bundled `res/raw/callhelper_root_ca.pem` (`cleartextTrafficPermitted="false"`).
   - `KeystoreEd25519.kt`: JCA `Ed25519` (API 33+ only! — `DEF-08`), private key wrapped with `AndroidKeyStore` AES-256-GCM.
   - `SecureSessionStore.kt`: Stores `server_host`, `account_code`, `auth_method`, `device_id`, `fcm_token`, and AES-256-GCM wrapped JWT (no refresh token!).
   - `SipWssClient.kt`: 452-line custom RFC 3261/7118 client (`DEF-06`, `DEF-07`).
   - `WebRtcAudioEngine.kt`: `io.github.webrtc-sdk:android:150.7871.10`, non-trickle SDP gathering, `IceTransportsType.ALL`, no `restartIce()` (`DEF-07`).
   - `CallForegroundService.kt`: Holds `FOREGROUND_SERVICE_TYPE_PHONE_CALL|MICROPHONE`, `WIFI_MODE_FULL_LOW_LATENCY`, timed `PARTIAL_WAKE_LOCK`, bridges SIP + WebRTC + Core-Telecom + FCM.
   - `CallTelecomManager.kt`: Jetpack `core-telecom` `CallsManager.addCall()` — **incoming only** (`DEF-22`).
   - `CallHelperFirebaseMessagingService.kt` + `FcmWakeupHook.kt`: Handles data-only `INCOMING_CALL` FCM push in Deep Doze.
3. **Web Dialer (`web-dialer/src/`):**
   - `proxy.ts` (Next.js 16 server-side proxy): strips client `x-proxy-secret` and **`x-forwarded-for`** (`DEF-19`), stamps server `PROXY_SHARED_SECRET`.
   - `next.config.ts`: explicit rewrite allowlist to `127.0.0.1:8000` (blocks internal callbacks like `/route/resolve`, `/push/incoming-call`, `/cdrs/complete`).
   - `lib/api.ts`: stores JWT in **`localStorage`** (`DEF-20`), calls allowlisted `/api/v1/*`.
   - `lib/useSipPhone.ts`: mature `SIP.js ^0.21.2` over `wss://<host>:8089/ws`, `restartIce()`, WS auto-reconnect, `all` vs `relay` ICE policy toggle, live `getStats()`.
   - `components/NetworkLabView.tsx`: includes broken `Add Peered Route` form posting to `X-Internal-Token`-only `POST /api/v1/enum` (`DEF-02`).
4. **Offline LAN (`offline-lan/lan_peer.py`):**
   - 966-line standalone Python `aiortc` + `aiohttp` prototype: UDP multicast `239.255.42.99:45454` discovery, embedded zero-CDN HTML/JS browser UI, `POST /signal/offer` SDP exchange, `iceServers=[]`, `TCPConnector(ssl=False)` (`DEF-11`), zero auth/signing (`DEF-12`), zero integration with Android or Web (`DEF-10`).
5. **Infrastructure (`infra/`):**
   - `docker-compose.yml`: 7 ARM64 services, loopback-only plaintext ports (`15060`, `5060`, `8080`, `8000`, `5432`, `8088`).
   - `kamailio/kamailio.cfg`: 6.1.6 TLS/WSS proxy, `pike`+`htable` anti-flood (`172.28.0.1`/`127.0.0.1` alert-only), `EDGE_HARDEN` header stripping.
   - `asterisk-core/config/`: `pjsip.conf.tmpl` (`endpoint_identifier_order=auth_username,username`, reject-only `[from-trunk-reject]`, `direct_media=no`, `rtp_timeout=30`, `tos_audio=ef`), `extensions.conf` (`sub-smart-route`, `sub-check-pstn-allowlist`, `sub-cdr-complete`, `L()` cutoff, `[from-guest]`).
   - `coturn/turnserver.conf.tmpl`: `denied-peer-ip` SSRF blocking (loopback, link-local, RFC1918/CGNAT/ULA), explicit `allowed-peer-ip` for `asterisk-core` + `${EXTERNAL_MEDIA_IP}`, `user-quota=12`, `total-quota=100`, `max-bps=128000`.

---

## 3. Actual-Behavior Mermaid Diagrams (11 Required Flows)

### 3.1 Complete System Architecture
```mermaid
flowchart LR
    subgraph Clients["Clients"]
        AND["Android APK (Kotlin + SipWssClient + WebRTC 150)"]
        WEB["Web Dialer (Next.js 16 + SIP.js 0.21.2)"]
        GST["Guest Browser (/c/token)"]
        LANP["Standalone lan_peer.py (DISCONNECTED)"]
    end
    subgraph Host["macOS OrbStack Edge"]
        NXP["Next.js proxy.ts (:3000 HTTPS + X-Proxy-Secret)"]
        API["control-api (:8000 loopback, non-root)"]
        KAM["Kamailio 6.1.6 (:5061 TLS, :8443 WSS; :5060/:8080 loopback)"]
        AST["Asterisk 22.12.0 (:8089 WSS, :8088 ARI loopback, :15060 loopback)"]
        TURN["Coturn 4.19.2 (:3478/:5349, SSRF denied-peer-ip)"]
        PG["PostgreSQL 16 (:5432 loopback, no Alembic)"]
        MC["asterisk-mock-carrier (loopback :25060)"]
        PV["asterisk-peer-voip (loopback :26060)"]
    end
    FCM["Firebase Spark FCM HTTP v1 (PUSH_PROVIDER=disabled default)"]
    AND -->|"HTTPS :3000"| NXP
    WEB -->|"HTTPS :3000"| NXP
    GST -->|"HTTPS :3000"| NXP
    NXP -->|"Allowlisted routes + X-Proxy-Secret"| API
    AND -->|"WSS :8089 (DIRECT — bypasses Kamailio!)"| AST
    WEB -->|"WSS :8089 (DIRECT — bypasses Kamailio!)"| AST
    GST -->|"WSS :8089 (DIRECT — bypasses Kamailio!)"| AST
    AND -.->|"STUN/TURN"| TURN
    WEB -.->|"STUN/TURN"| TURN
    AST -->|"X-Internal-Token (CURLOPT)"| API
    API --> PG
    AST -->|"ODBC Realtime (MD5 ps_auths)"| PG
    AST -->|"SIP Trunk"| KAM
    KAM --> MC
    KAM --> PV
    API -.->|"When PUSH_PROVIDER=fcm"| FCM
    FCM -.->|"Data-only HIGH"| AND
    LANP -.->|"UDP 239.255.42.99 (NO AUTH, ssl=False)"| LANP
```

### 3.2 Component Dependencies
```mermaid
flowchart TD
    UI_W["web-dialer UI"] --> SIPJS["sip.js 0.21.2 (MD5-only)"]
    UI_W --> NXP["src/proxy.ts + next.config.ts"]
    UI_A["Android UI + CallForegroundService"] --> SIPA["Custom SipWssClient.kt (DEF-06)"]
    UI_A --> WRTA["WebRtcAudioEngine.kt (No restartIce)"]
    UI_A --> KT["KeystoreEd25519.kt (API 33+ only)"]
    UI_A --> CT["CallTelecomManager (Incoming only)"]
    NXP --> API["control-api FastAPI"]
    API --> RL["In-Memory Rate Limiters (DEF-04)"]
    API --> DB["PostgreSQL 16 (Init SQL only)"]
    API --> ARI["Asterisk ARI (:8088 reachability only)"]
    AST["Asterisk 22 Dialplan"] --> API
    AST --> DB
    AST --> KAM["Kamailio 6.1.6"]
    OFF["offline-lan/lan_peer.py"] --> AIORTC["aiortc + aiohttp (ISOLATED)"]
```

### 3.3 Registration Flow *(Actual: Missing Refresh on Android)*
```mermaid
sequenceDiagram
    participant W as Web (SIP.js)
    participant A as Android (SipWssClient.kt)
    participant AST as Asterisk 22 (:8089 WSS)
    participant PG as Postgres (ps_auths MD5 HA1)
    W->>AST: WSS REGISTER (expires=300)
    AST->>PG: ODBC lookup ps_aors / ps_auths
    AST-->>W: 401 WWW-Authenticate (MD5, qop=auth)
    W->>AST: REGISTER + Authorization (MD5)
    AST-->>W: 200 OK (SIP.js schedules auto-refresh)
    A->>AST: WSS REGISTER (expires=300)
    AST-->>A: 401 WWW-Authenticate (MD5)
    A->>AST: REGISTER + Authorization (static nc=00000001)
    AST-->>A: 200 OK
    Note over A,AST: DEF-06 GAP: SipWssClient.kt has NO refresh timer & NO auto-reconnect — expires silently after 300s!
```

### 3.4 Authentication Flow *(Password + Ed25519)*
```mermaid
sequenceDiagram
    participant C as Client (Web or Android)
    participant P as Next.js proxy.ts
    participant API as control-api
    participant PG as Postgres
    C->>P: POST /api/v1/auth/login (or /ed25519/challenge)
    Note over P: Strips client XFF & x-proxy-secret<br/>Injects server X-Proxy-Secret
    P->>API: Forwarded request
    API->>API: _client_ip() checks TRUSTED_PROXIES + hmac(X-Proxy-Secret)
    API->>API: In-memory limiter check (DEF-04: single-worker only)
    API->>PG: Verify password or lookup Ed25519 pubkey
    Note over API: /ed25519/challenge always returns 200 (M3 fix)
    API-->>C: JWT access_token (no refresh token)
    Note over C: Web stores JWT in localStorage (DEF-20)<br/>Android wraps JWT in AndroidKeyStore AES-256-GCM
```

### 3.5 Outgoing IP Call (`ROUTE_FREE_IP`)
```mermaid
sequenceDiagram
    participant U1 as Caller (1001)
    participant AST as Asterisk 22
    participant API as control-api
    participant PG as Postgres
    participant U2 as Callee (1002)
    U1->>AST: INVITE 1002 (WSS :8089 + SDP Offer)
    AST-->>U1: 401 -> Digest MD5 auth -> ok
    AST->>API: GET /api/v1/route/resolve (X-Internal-Token)
    API->>PG: ENUM lookup + resolve_caller_cli() ownership check + INSERT CDR (ROUTED)
    API-->>AST: ROUTE_FREE_IP (dial_target=1002, fallback=+919999000002)
    AST->>U2: Dial(PJSIP/1002, 6s)
    U2-->>AST: 180 Ringing -> 200 OK (SDP Answer)
    AST-->>U1: 200 OK (direct_media=no, Opus anchored in Asterisk)
    U1<-->AST: DTLS-SRTP Opus (Hop 1)
    AST<-->U2: DTLS-SRTP Opus (Hop 2)
```

### 3.6 Incoming IP Call *(Android vs. Web)*
```mermaid
sequenceDiagram
    participant AST as Asterisk 22
    participant A as Android (CallForegroundService)
    participant CT as Core-Telecom (CallsManager)
    participant UI as IncomingCallActivity
    AST->>A: WSS INVITE (1001 -> 1002)
    A-->>AST: 100 Trying + 180 Ringing
    A->>CT: addCall(DIRECTION_INCOMING)
    A->>UI: Full-screen CallStyle Notification + ringtone
    UI->>A: User taps Answer
    A->>A: WebRtcAudioEngine.createAnswerSdp() (full gather <=5.1s)
    A-->>AST: 200 OK (SDP Answer)
    Note over A,AST: Note: Outgoing calls do NOT register in CallTelecomManager (DEF-22)
```

### 3.7 Offline LAN Call *(Actual Standalone Prototype — Unintegrated)*
```mermaid
sequenceDiagram
    participant N1 as lan_peer.py (Alice)
    participant MCAST as UDP Multicast 239.255.42.99:45454
    participant N2 as lan_peer.py (Bob)
    N2->>MCAST: Unsigned JSON beacon (peer_id, name, ip, port)
    MCAST-->>N1: Discovered Bob (ZERO signature verification)
    N1->>N2: POST /signal/offer (ssl=False! Spoofable from_peer_id/from_name!)
    Note over N2: DEF-12: Accepts ANY caller without auth (EV-05: HTTP 200)
    N2-->>N1: 200 OK (aiortc SDP Answer, iceServers=[])
    N1<-->N2: DTLS-SRTP Opus (host candidates, unauthenticated DTLS fingerprint)
```

### 3.8 Guest Call (`/c/<token>`)
```mermaid
sequenceDiagram
    participant H as Host (1001, JWT)
    participant API as control-api
    participant PG as Postgres
    participant G as Logged-Out Guest Browser
    participant AST as Asterisk 22 ([from-guest])
    H->>API: POST /api/v1/guest-links
    API->>PG: INSERT guest_call_links (10m TTL) + ps_endpoints/auths/aors (guest_*)
    API-->>H: https://<host>:3000/c/<128-bit-token>
    G->>API: GET /api/v1/guest-links/<token> -> 200 (CLI + status)
    G->>API: POST /api/v1/guest-links/<token>/accept -> guest_* WSS creds (ACTIVE)
    G->>AST: WSS INVITE creator (locked by router_logic to creator_account only)
    AST->>H: Ring host (ROUTE_GUEST_WEB_IP, ₹0.0000)
    H<-->G: Audio via Asterisk B2BUA
    Note over AST,PG: On hangup -> sub-cdr-complete -> complete_guest_link() deletes guest_* rows; re-open -> HTTP 410
```

### 3.9 Pre-Answer Carrier Fallback
```mermaid
sequenceDiagram
    participant U1 as Caller (1001)
    participant AST as Asterisk 22
    participant API as control-api
    participant KAM as Kamailio -> mock-carrier
    U1->>AST: INVITE +918000001002
    AST->>API: GET /api/v1/route/resolve (X-Internal-Token)
    API-->>AST: ROUTE_FREE_IP (fallback=+919999000002)
    AST->>AST: Check PJSIP_DIAL_CONTACTS(1002) & DEVICE_STATE
    Note over AST: If UNAVAILABLE (or 6s NOANSWER timeout):
    AST->>API: POST /api/v1/cdrs/failover (X-Internal-Token, reason)
    AST->>KAM: Dial(PJSIP/+919999000002@kamailio-trunk-opus)
    KAM-->>AST: 200 OK (Echo/Tone)
    AST-->>U1: 200 OK (no hangup; failover_ms ~14 ms when offline)
    Note over AST: MISSING: Mid-call permanent loss ARI bridge rescue (DEF-13)
```

### 3.10 Call Termination & CDR Lifecycle
```mermaid
sequenceDiagram
    participant U as Caller/Callee
    participant AST as Asterisk 22 (sub-cdr-complete)
    participant API as control-api
    participant PG as Postgres (call_detail_records)
    U->>AST: BYE
    AST->>API: POST /api/v1/cdrs/complete (X-Internal-Token, DIALEDTIME, ANSWEREDTIME)
    API->>PG: UPDATE call_detail_records SET disposition, duration_sec, billsec, ended_at
    Note over API,PG: GAPS: (1) If control-api restarts mid-call, CDR stays stuck ROUTED (seen #210).<br/>(2) Public IP & lat/long NOT stored (required for DoT Internet Telephony).<br/>(3) No CEL/split-leg table for ARI handovers.
```

### 3.11 FCM Incoming-Call Wake-Up *(Deep Doze)*
```mermaid
sequenceDiagram
    participant AST as Asterisk 22
    participant API as control-api
    participant FCM as Google FCM HTTP v1
    participant AND as Android (Deep Doze)
    AST->>API: GET /api/v1/route/resolve -> has_push_token=1, wait=6-8s
    AST->>API: POST /api/v1/push/incoming-call (X-Internal-Token)
    API->>FCM: Data-only HIGH (TTL 25s, NO notification block)
    FCM->>AND: onMessageReceived() (PARTIAL_WAKE_LOCK 25s)
    AND->>AND: Load JWT from SecureSessionStore (DEF-21: NO refresh if expired!)
    AND->>AST: Connect WSS :8089 + REGISTER
    AST-->>AND: Re-forked INVITE (within polling loop)
    AND->>AND: CallTelecomManager.addCall() + CallStyle full-screen ring
```

---

## 4. Revalidated Defect Register (`DEF-01`–`DEF-16` + New `DEF-17`–`DEF-22`)

| ID | Issue | Sev | Source Path / Symbol | Code / Runtime Evidence | Status | Confidence | Recommended Remediation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **DEF-01** | Global virtual-number pool cross-account exposure | **High** | [main.py:815-836](../../../control-api/app/main.py#L815-L836) (`get_pool_status`) | **E2** ([EV-02](evidence/EV-02_defect_repro_pool_and_enum.txt)): `1002` JWT returned HTTP `200` exposing `1001` & `1003` `account_code`, `number_e164`, `label`, `is_default_cli`, `last_used_at`. | **OPEN** | High | Restrict full pool to admin/internal role; for user JWT return only caller's own numbers + aggregate available count. |
| **DEF-02** | Network Lab ENUM write auth mismatch | **Medium** | [NetworkLabView.tsx:53-69](../../../web-dialer/src/components/NetworkLabView.tsx#L53-L69) vs [main.py:890-894](../../../control-api/app/main.py#L890-L894) | **E2** ([EV-02](evidence/EV-02_defect_repro_pool_and_enum.txt)): `POST /api/v1/enum` with user JWT returned **HTTP `401`** direct and via Next.js proxy. | **OPEN** | High | Remove write form from user UI (or gate behind an explicit admin session), keeping UI read-only. |
| **DEF-03** | Daily PSTN budget concurrency race | **High** | [router_logic.py:272-274](../../../control-api/app/router_logic.py#L272-L274) (`get_daily_real_pstn_used_seconds`) | **E2** ([EV-03](evidence/EV-03_defect_repro_pstn_race_and_ratelimit.txt)): 5 parallel calls against `60 s` budget on `callhelper_test` → **`5/5` allowed (`300 s` exposure)**. | **OPEN** | High | Add atomic pre-call reservation rows (`reserved_seconds`) guarded by `pg_advisory_xact_lock`, reconciled on hangup. |
| **DEF-04** | Process-local in-memory rate limiting | **Medium** | [security.py:69-99](../../../control-api/app/security.py#L69-L99), [guest_links.py:22-50](../../../control-api/app/guest_links.py#L22-L50) | **E2** ([EV-03](evidence/EV-03_defect_repro_pstn_race_and_ratelimit.txt)): 2 simulated workers allowed **`10` failures before `429`** (threshold = 5). | **OPEN** | High | Move sliding-window counters to Redis (Lua script) or shared DB table for multi-worker deployments. |
| **DEF-05** | SIP credential derivation & rotation | **Low** *(was Medium)* | [security.py:112-120](../../../control-api/app/security.py#L112-L120) (`derive_sip_password`) | **E1**: Dedicated `SIP_DERIVATION_KEY` + `SIP_KEY_VERSION` **fixed in Phase 17**; residual gap = no key-rotation rehash CLI/runbook. | **PARTIALLY FIXED** | High | Keep key separation; add versioned rotation tool (re-hashes `ps_auths` rows on `SIP_KEY_VERSION` bump). |
| **DEF-06** | Custom Android SIP protocol gaps | **High** | [SipWssClient.kt:1-452](../../../mobile-app/android/app/src/main/java/com/callhelper/wifiphone/sip/SipWssClient.kt#L1-L452) | **E1** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): Missing `CANCEL` on early hangup (L221), missing `REGISTER` refresh (`expires=300`), missing `re-INVITE`/`UPDATE`/`Record-Route`, static `nc=00000001`. | **OPEN** | High | Retire custom parser after Gate 2 bake-off (replace with unified JSON/WSS gateway or PJSIP/Linphone SDK). |
| **DEF-07** | Android reconnect & ICE recovery absent | **High** | [WebRtcAudioEngine.kt:1-324](../../../mobile-app/android/app/src/main/java/com/callhelper/wifiphone/webrtc/WebRtcAudioEngine.kt#L1-L324), `CallForegroundService.kt` | **E1** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): `ZERO_MATCHES` for `NetworkCallback`, `restartIce`, `GATHER_CONTINUALLY`, `bindSocket`. | **OPEN** | High | Implement `ConnectivityManager.NetworkCallback`, WS backoff reconnect, and ICE restart (validated in `EXP-2`). |
| **DEF-08** | Ed25519 API 26–32 incompatibility | **High** | [build.gradle.kts:43](../../../mobile-app/android/app/build.gradle.kts#L43) (`minSdk=26`) vs [KeystoreEd25519.kt:79](../../../mobile-app/android/app/src/main/java/com/callhelper/wifiphone/net/KeystoreEd25519.kt#L79) | **E1** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): JCA `"Ed25519"` requires API 33+ Conscrypt. *Runtime on API 32 is **INCONCLUSIVE** (no API 26–32 device/emulator attached).* | **OPEN (Runtime Inconclusive)** | High (static) | Adopt Google Tink / Lazysodium / BouncyCastle (or raise `minSdk=33` — not recommended for India Android base). |
| **DEF-09** | Stale React Native / iOS docs | **Low** | `GEMINI.md:34`, `mobile-app/README.md`, `lab-viability-report.md`, `README.md` (`13 B`) | **E1** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): References deleted `ConnectionService` / `CallKit` / React Native files. | **OPEN** | High | Rewrite `README.md`, `mobile-app/README.md`, and update `GEMINI.md` after Gate 3. |
| **DEF-10** | Missing offline LAN integration | **High** | `offline-lan/lan_peer.py` | **E1** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): `ZERO_MATCHES` in `mobile-app/` and `web-dialer/`. | **OPEN** | High | Embed `NsdManager` + signed direct LAN WebRTC directly into Android client (Gate 6). |
| **DEF-11** | Insecure TLS verification in LAN | **High** | [lan_peer.py:849](../../../offline-lan/lan_peer.py#L849) | **E1** ([EV-05](evidence/EV-05_defect_repro_offline_lan.txt)): `TCPConnector(ssl=False)` disables cert validation completely. | **OPEN** | High | Replace blind TLS bypass with Ed25519-signed SDP/DTLS fingerprint verification + pinned self-signed cert. |
| **DEF-12** | Unauthenticated LAN signaling & peer ID | **High** | [lan_peer.py:694-806](../../../offline-lan/lan_peer.py#L694-L806) | **E2** ([EV-05](evidence/EV-05_defect_repro_offline_lan.txt)): Spoofed `from_peer_id="spoofed-ceo-0000"` returned **HTTP `200`** with `1851`-byte SDP answer. | **OPEN** | High | Mandate Ed25519 signature over `{peer_id, dtls_fingerprint, nonce, timestamp}` + QR/TOFU/SAS trust. |
| **DEF-13** | Missing ARI active-call continuity code | **High** | `docs/research/mid-call-continuity-spec.md` only | **E1**: Zero Stasis/`/ari/bridges` implementation anywhere in repo. | **OPEN** | High | Prototype in Gate 2 `EXP-3` before committing to Asterisk ARI vs. LiveKit room anchoring. |
| **DEF-14** | SQL init scripts vs. real migrations | **Medium** | `infra/postgres/init/001..009_*.sql` | **E1** ([EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)): No Alembic/Flyway version tracking; scripts only run on fresh volume. | **OPEN** | High | Adopt Alembic migrations in Gate 4. |
| **DEF-15** | `mkcert`-dependent Gradle `preBuild` | **Medium** | [build.gradle.kts:19](../../../mobile-app/android/app/build.gradle.kts#L19) | **E2** ([EV-04](evidence/EV-04_defect_repro_android_and_gradle.txt)): `PATH=/usr/bin:/bin` repro raised `FileNotFoundError: 'mkcert'` (Java `IOException` on clean clone). | **OPEN** | High | Guard with `runCatching` or move `copyMkcertCa` strictly to an opt-in `debugLab` flavor. |
| **DEF-16** | Missing CI automation | **Medium** | `.github/workflows` absent | **E1** ([EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)): `No such file or directory`. | **OPEN** | High | Add GitHub Actions for `pytest`, `pip-audit`, `eslint`/`tsc`, `npm audit`, `kamailio -c`, Gradle `lintDebug`. |

### Newly Identified Cross-Component Defects (`DEF-17`–`DEF-22`)

| ID | Issue | Sev | Location | Impact & Remediation |
| --- | --- | --- | --- | --- |
| **DEF-17** | Asterisk `:8089` WSS bypasses Kamailio edge | **High** | `infra/docker-compose.yml`, `pjsip.conf.tmpl` | Primary browser/Android WebRTC transport skips Kamailio `pike`/`htable` and `EDGE_HARDEN`. Put **Kamailio + `rtpengine`** (or Option B edge) in front of Asterisk in production. |
| **DEF-18** | Missing Public IP / geo fields in CDRs | **Medium** *(Reg Blocker for Tier 3)* | `call_detail_records` schema ([EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)) | DoT Internet Telephony rules mandate storing **originating/terminating Public IP** (and lat/long where feasible) in CDRs. Add before any external Tier 3 trial. |
| **DEF-19** | `web-dialer/src/proxy.ts` strips `X-Forwarded-For` globally | **Medium** | [proxy.ts:19](../../../web-dialer/src/proxy.ts#L19) | Correct anti-spoofing fix for local dev, *but* behind a real reverse proxy (Nginx/Caddy/Cloudflare) it collapses every web user onto one shared IP bucket (`127.0.0.1` / `172.28.0.1`). Production needs right-most untrusted hop extraction. |
| **DEF-20** | Web JWT & Ed25519 private key stored in `localStorage` | **Medium** | [api.ts:27](../../../web-dialer/src/lib/api.ts#L27), [LoginScreen.tsx:95](../../../web-dialer/src/components/LoginScreen.tsx#L95) | Any XSS exfiltrates bearer JWTs and Ed25519 private keys. Migrate JWT to `HttpOnly; Secure; SameSite=Strict` cookies and store web Ed25519 keys as non-extractable WebCrypto keys / IndexedDB (with warning). |
| **DEF-21** | No JWT refresh token lifecycle (FCM wake-up expiry) | **Medium** | `SecureSessionStore.kt`, `control-api/app/main.py` | When a saved JWT expires, a Deep-Doze FCM wake-up fails silently calling `/sip-credentials` (`401`). Add short-TTL access JWT + rotating device-bound refresh credential (Ed25519 challenge!). |
| **DEF-22** | `CallTelecomManager` lacks outgoing call registration | **Low** | [CallTelecomManager.kt:30-42](../../../mobile-app/android/app/src/main/java/com/callhelper/wifiphone/telecom/CallTelecomManager.kt#L30-L42) | Only `DIRECTION_INCOMING` calls register with Android Telecom; outgoing calls miss native BT/car-kit audio routing and GSM call-hold preemption. |

---

## 5. Cross-Component Audit (8 End-to-End Flow Checks)

1. **Android ↔ FastAPI:** `ControlApiClient` uses `https://<host>:3000/api/v1/*` with `callhelper_root_ca.pem` — matches schemas, *except* no refresh flow when JWT expires (`DEF-21`).
2. **Web ↔ FastAPI:** `NetworkLabView.tsx` sends browser JWT to internal-only `POST /api/v1/enum` (`DEF-02`), and `next.config.ts` allows `/api/v1/numbers/pool` exposing all users (`DEF-01`).
3. **SIP Credentials ↔ PJSIP Realtime:** `compute_sip_md5_cred()` writes `auth_type='md5'`, `password=NULL` (`0` plaintext rows in DB). Works with `sip.js@0.21.2` and `SipWssClient.kt`, *but* Asterisk 22.12 marks `md5_cred` deprecated (`EV-01`).
4. **Browser SDP ↔ Asterisk:** `webrtc=yes`, `dtls_auto_generate_cert=yes`, `direct_media=no`, `rtp_timeout=30`, Opus + FEC enabled; works cleanly in `webrtc-call-test.mjs` (`7/7`).
5. **FCM Payload ↔ Android Notification:** Data-only `HIGH` (`TTL 25s`, no `notification` block) matches `CallHelperFirebaseMessagingService.onMessageReceived()`. Asterisk 22 `JSON_DECODE()` boolean→`"1"` quirk handled in `extensions.conf`. Gap: `DEF-21` JWT expiry.
6. **Guest Links ↔ `[from-guest]`:** `router_logic.py` locks `guest_*` callers strictly to `creator_account`, preventing toll fraud; `complete_guest_link()` deletes `ps_*` rows. Gap: `complete_guest_link()` relies on Asterisk hangup hook surviving `control-api` restarts (otherwise requires periodic TTL sweep cron!).
7. **DB Transactions ↔ CDR Lifecycle:** Restarting `control-api` mid-call leaves CDRs stuck `ROUTED` (previously observed `#210`); `get_daily_real_pstn_used_seconds()` lacks transactional reservation/lock (`DEF-03`).
8. **Network Change ↔ WebRTC `PeerConnection`:** Web has `restartIce()` (`992 ms` sim / `10.2 s` DHCP drop); **Android has zero `NetworkCallback` or `restartIce()`** (`DEF-07`).

---

## 6. Security Assessment

### Trust-Boundary Diagram
```mermaid
flowchart LR
    EXT["Untrusted Internet / LAN Peers"] -->|"T1: HTTPS :3000"| NXP["Next.js proxy.ts"]
    EXT -->|"T2: WSS :8089 / TLS :5061"| EDGE["Asterisk :8089 / Kamailio :8443"]
    EXT -->|"T3: UDP 239.255.42.99 / :8765"| LAN["lan_peer.py (NO AUTH BOUNDARY!)"]
    NXP -->|"X-Proxy-Secret"| API["control-api (UID 501)"]
    EDGE -->|"X-Internal-Token"| API
    API --> PG["Postgres (Internal Only)"]
```

- **Identity & Device Trust Model (5-Layer Separation):** Currently conflates **user authentication** (password or Ed25519) with **device identity** (random `and-<uuid>` string, unattested!), **key custody** (`AndroidKeyStore` AES-GCM on Android vs. plaintext `localStorage` on Web), **account recovery** (none for SIM-less!), and **peer verification** (central DB online vs. **none** offline!).
- **Auth/Authz & API Ownership Summary:** Unauth `/cdrs`, `/enum`, `/numbers/pool`, `/trunk/status`, `/route/resolve` → `401`. Internal routes blocked at Next.js proxy. **FAIL:** `GET /api/v1/numbers/pool` leaks other users' DIDs (`DEF-01`); `POST /api/v1/enum` UI mismatch (`DEF-02`).
- **SIP Threat Register:** `C1` unauth relay **CLOSED**; **OPEN:** direct `:8089` WSS bypasses Kamailio `pike` (`DEF-17`), no `fail2ban` on Asterisk `security.log`, MD5 `md5_cred` deprecated (`EV-01`).
- **LAN Threat Register:** **OPEN:** unauthenticated multicast beacons, spoofable `POST /signal/offer` (`DEF-12`), `ssl=False` (`DEF-11`), zero replay protection or peer pinning.
- **TURN Abuse Assessment:** Ephemeral HMAC REST credentials, `denied-peer-ip` SSRF blocking (loopback, `169.254.0.0/16`, RFC1918/CGNAT/ULA), `user-quota=12`, `total-quota=100`, `max-bps=128000` — **STRONG** (minor note: verify `turns:` TLS `:443` in `EXP-4`).
- **Encryption Boundary Matrix:**

| Layer / Mechanism | What It Protects | What It Does **NOT** Protect | Call_Helper Status |
| --- | --- | --- | --- |
| **TLS 1.3 / HTTPS / WSS** | Signaling & REST API in transit | Server compromise; media payloads | Active (local `mkcert`); broken in `lan_peer.py` (`ssl=False`) |
| **DTLS-SRTP** | RTP media confidentiality/integrity **per peer-connection leg** | Does **not** prevent a B2BUA (`asterisk-core`) from decrypting/hearing audio | Active on all WebRTC legs |
| **Hop-by-Hop Media Encryption** | Leg 1 (`User A ↔ Asterisk`) + Leg 2 (`Asterisk ↔ User B`) separately encrypted | Asterisk sees plaintext PCM/Opus (required for transcoding/bridging/LI) | **Current Tier 2/3 behavior — NOT E2EE** |
| **Genuine End-to-End Encryption (E2EE)** | Audio unreadable even by server (verified DTLS fingerprints or SFrame RFC 9605) | Incompatible with PSTN breakout & server-side mixing/LI | **Only achievable on Tier 1 P2P once Ed25519-signed fingerprints land** (`DEF-12`) |

---

## 7. 8-Tier Feature Classification Table

| Capability | Category (1–8) | Basis |
| --- | --- | --- |
| Password & Ed25519 Web Auth + Invite Gate + Uniform Challenge | **1. Fully implemented & independently verified** | `35/35` pytest + Playwright `7/7` + live H1 probes |
| Pre-Answer IP→Carrier Failover + Guest Links + Coturn SSRF | **1. Fully implemented & independently verified** | Live POCO F4 5G Phase 6/7/8 runs (`561148a`) |
| Deep-Doze FCM HTTP v1 Wake-Up (Android 14) | **2. Implemented but not sufficiently verified** | 1 device (`POCO F4 5G`); untested on Samsung/Pixel/Oppo & lacks JWT refresh (`DEF-21`) |
| Pluggable Real PSTN Trunk & Cost Guardrails | **3. Partially implemented** | `DEF-03` budget race confirmed; never tested against an external licensed Indian carrier |
| Multi-Number Pool & Management | **3. Partially implemented** | `DEF-01` cross-account leak confirmed ([EV-02](evidence/EV-02_defect_repro_pool_and_enum.txt)) |
| Native Android Calling App (`mobile-app/android/`) | **3. Partially implemented** | `DEF-06`, `DEF-07`, `DEF-08`, `DEF-15`, `DEF-22` open |
| Offline Local Wi-Fi P2P (`offline-lan/lan_peer.py`) | **4. Prototype** *(also **5. Implemented, not integrated**)* | `DEF-10`, `DEF-11`, `DEF-12` confirmed ([EV-05](evidence/EV-05_defect_repro_offline_lan.txt)) |
| Network Lab ENUM Write Form (`NetworkLabView.tsx`) | **6. Broken or inconsistent** | `DEF-02` returns `401` ([EV-02](evidence/EV-02_defect_repro_pool_and_enum.txt)) |
| Mid-Call Active Continuity (Asterisk ARI Bridge Swap) | **7. Documented but not implemented** | `mid-call-continuity-spec.md` only (`DEF-13`) |
| Database Migrations (`Alembic`) & CI (`.github/workflows`) | **7. Documented / Missing** | `DEF-14`, `DEF-16` |
| Router-Free Wi-Fi Aware/Direct & Multi-OEM Field Matrix | **8. Not investigated** | Scheduled for Gate 2 `EXP-5` |

---

## 8. Part E Technical Deep-Dive Corrections

1. **Android `Network.bindSocket()` vs. True Make-Before-Break:** `Network.bindSocket()` routes an individual socket over a specific Android `Network` handle (`netId`). **It does NOT automatically give WebRTC make-before-break ICE!** WebRTC requires `AndroidNetworkMonitor` (`NetworkMonitorAutoDetect`) initialized with application context, `ACCESS_NETWORK_STATE` / `CHANGE_NETWORK_STATE`, `ConnectivityManager.requestNetwork()` to *keep* the secondary network up, and either `ContinualGatheringPolicy.GATHER_CONTINUALLY` + trickle ICE or an explicit `restartIce()` SDP renegotiation. Verify this empirically in `EXP-2` against `io.github.webrtc-sdk:android:150.7871.10`.
2. **Browser Offline Discovery Reality:** Browsers have **no raw UDP/multicast socket API**. WebRTC hides private IPs behind mDNS UUID `.local` names. Chrome's **Local Network Access (LNA)** permission gates Public→Local/Loopback traffic behind a prompt, alongside OS-level "Local Network" prompts. Realistic cross-platform Tier 1 design: **Native Android handles serverless mDNS/DNS-SD discovery; browsers join via an explicit LAN node URL/QR (`https://<lan-ip>`).**
3. **Ed25519 Identity & API 26–32:** Separate *(a) account auth, (b) device identity, (c) key custody, (d) recovery, (e) peer verification*. Because JCA `"Ed25519"` is API 33+ Conscrypt only while `minSdk=26`, use Tink/Lazysodium/BouncyCastle (wrapping keys in `AndroidKeyStore` AES-256-GCM, available API 23+).
4. **SIP Digest RFC 8760 Capability ([EV-01](evidence/EV-01_repo_baseline_and_inventory.txt)):** **Important discovery!** Running `Asterisk 22.12.0` + `PJPROJECT 2.17` **DOES support `SHA-256` and `SHA-512-256`** (`password_digest`, `supported_algorithms_uas`, `supported_algorithms_uac`) and marks `md5_cred` **`(deprecated)`**. However, **`sip.js@0.21.2` hard-aborts any algorithm other than `"MD5"`** ([digest-authentication.js:41](../../../web-dialer/node_modules/sip.js/lib/core/messages/digest-authentication.js#L41)) and `SipWssClient.kt` hardcodes MD5. Upgrading to RFC 8760 SHA-256 therefore requires either client upgrade/patching or **eliminating client-facing SIP** (Option B).
5. **Telecommunications (Regulatory Sandbox) Rules, 2026 (`G.S.R. 905(E)`):** Notified **October 21, 2026** (draft `G.S.R. 736(E)`, Nov 27, 2024). Non-refundable **₹10,000** fee; initial **24 months** (+12 mo extensions); exemptions are **case-by-case** (TRAI consulted where applicable). **Crucial boundary:** Sandbox approval is **strictly non-commercial** — services cannot be sold commercially and participating users must consent voluntarily and **cannot be charged fees** during the sandbox. Post-sandbox commercial deployment requires separate authorization under the Telecommunications Act, 2023.
6. **Asterisk ARI Active-Call Recovery Mechanics:** When `legB` dies mid-call, **`legA` (Caller) must stay alive inside an ARI holding/mixing bridge** (with `direct_media=no` anchoring RTP in Asterisk from the start). Asterisk originates a brand-new channel **`legC`** (new SIP Call-ID, new RTP ports, new CDR), plays comfort audio to `legA` during setup, then executes `removeChannel(legB)` + `addChannel(legC)`. Rapid swaps can introduce brief jitter/clipping, and standard Asterisk CDRs **split `legA`/`legB`/`legC`** — requiring **CEL (`LINKED`/`BRIDGE_ENTER`/`BRIDGE_EXIT`)** plus a shared master `call_session_id` channel variable. **A 4–8 second rescue gap is zero-drop recovery, NOT seamless handover.**
