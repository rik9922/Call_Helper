# Document 10 — Phased Implementation Roadmap (Gates 4–10)

- **Document ID:** `DOC-10` (`PHASED_IMPLEMENTATION_ROADMAP.md`)
- **Stage:** Stage 3 / Gate 3 — Executable Engineering Roadmap *(Begins ONLY After Gate 3 Approval)*
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

> **Rule:** Every gate closes **only** when its automated tests, live checks, and acceptance criteria pass with saved evidence. Each PR/gate stays modular and reversible.

---

## Gate Summary & Dependency Chain

```mermaid
flowchart LR
    G3["Gate 3: Arch Approval"] --> G4["Gate 4: Security & Foundation"]
    G4 --> G5["Gate 5: Core Calling & Resilience"]
    G5 --> G6["Gate 6: Offline LAN Integration"]
    G5 --> G7["Gate 7: Adaptive Path FSM"]
    G7 --> G8["Gate 8: ARI Active-Call Rescue"]
    G4 & G8 --> G9["Gate 9: Legal-Gated PSTN Track"]
    G6 & G8 --> G10["Gate 10: Load, Multi-OEM & VAPT"]
```

---

## Gate 4 — Security, Identity & Engineering Foundation
- **Closes:** `DEF-01`, `DEF-02`, `DEF-03`, `DEF-04`, `DEF-05` (rotation tool), `DEF-08`, `DEF-09`, `DEF-14`, `DEF-15`, `DEF-16`, `DEF-19`, `DEF-20`, `DEF-21`, `DEF-22`.
- **Dependencies:** Gate 3 approval.
- **File-Level Tasks:**
  - *DB (`alembic/`):* Initialize Alembic baseline matching `001`–`009`; add `010_devices_refresh_and_reservations` (`devices`, `refresh_tokens`, `call_sessions`, `call_legs`).
  - *Infra (`infra/docker-compose.yml`):* Add `redis:7-alpine` (`127.0.0.1:6379` internal only).
  - *Control API (`control-api/app/`):*
    - `main.py`: Fix `GET /api/v1/numbers/pool` cross-account leak (`DEF-01`); add `POST /api/v1/auth/refresh` & `/devices` CRUD (`DEF-21`); add startup stale-`ROUTED` reaper; add key-rotation CLI (`DEF-05`).
    - `router_logic.py`: Implement `pg_advisory_xact_lock` + in-flight `ROUTED` reservations per **`EV-11`** (`DEF-03`).
    - `security.py` & `guest_links.py`: Swap in-memory dicts for Redis Lua sliding-window limiter (`DEF-04`).
  - *Web (`web-dialer/`):* Remove `Add Peered Route` write form in `NetworkLabView.tsx` (`DEF-02`); switch JWT storage to `HttpOnly; Secure; SameSite=Strict` cookies (`DEF-20`); make `proxy.ts` support trusted right-most XFF when `TRUST_UPSTREAM_PROXY=true` (`DEF-19`).
  - *Android (`mobile-app/android/`):* Replace JCA `"Ed25519"` in `KeystoreEd25519.kt` with **Google Tink** wrapped in `AndroidKeyStore` AES-256-GCM (`DEF-08`); gate `copyMkcertCa` in `build.gradle.kts` behind `debugLab` flavor with safe fallback (`DEF-15`); add `DIRECTION_OUTGOING` to `CallTelecomManager.kt` (`DEF-22`); wire refresh token flow in `SecureSessionStore.kt` (`DEF-21`).
  - *CI & Docs:* Add `.github/workflows/ci.yml` (`pytest`, `pip-audit`, `eslint`, `tsc`, `npm audit`, `kamailio -c`, Gradle `lintDebug assembleDebug` without `mkcert`) (`DEF-16`); update `README.md`, `mobile-app/README.md`, `GEMINI.md` (`DEF-09`).
- **Acceptance Criteria:** `0` cross-account rows in `/numbers/pool`; `20`-thread PSTN burst allows `1/20` (`0 s` overspend); `2`-worker RL locks at exact global cap `5`; CI green from bare checkout without `mkcert`; API 26–32 emulator generates & signs Ed25519 cleanly; `0` CVEs.
- **Rollback:** Revert Git PR; Alembic `downgrade -1`; Redis optional flag.

## Gate 5 — Core Calling Modernization & Network Resilience
- **Closes:** `DEF-06`, `DEF-07`, `DEF-17`.
- **Dependencies:** Gate 4.
- **Tasks:**
  - Stand up lightweight **JSON/WSS Signaling Gateway** (FastAPI/Node/Go) talking WebRTC/ARI to `asterisk-core` (keeping Kamailio SIP gateway for optional desk phones).
  - Replace custom `SipWssClient.kt` on Android and optionally `SIP.js` on Web with the unified JSON/WSS client (`ADR-01`).
  - Wire **`ConnectivityManager.NetworkCallback`** + `requestNetwork()` + **`PeerConnection.restartIce()`** + `ContinualGatheringPolicy` in `WebRtcAudioEngine.kt` (`DEF-07`).
  - Close public Asterisk `:8089` binding (`DEF-17`); expose `turns:` on **TCP `:443`** (`ADR-05`).
- **Tests:** Run **`EXP-2`** (real Android Wi-Fi↔cellular/hotspot handoff, 10 trials), 10-min idle survival, early `CANCEL` ring-stop test, real UDP-blocked firewall `turns:443` test, and 2-device+ FCM Deep-Doze test.
- **Acceptance Criteria:** `≥9/10` calls survive Wi-Fi drop/switch without hangup (`median ≤1.5 s`, `p95 ≤3.5 s`); `CANCEL` stops remote ring `<1 s`; idle registration never expires; `turns:443` `loss <1%`; zero direct Asterisk `:8089` exposure.
- **Rollback:** Feature flag routes clients back to legacy SIP/WSS while gateway stabilizes.

## Gate 6 — Authenticated Native Offline LAN
- **Closes:** `DEF-10`, `DEF-11`, `DEF-12`.
- **Dependencies:** Gate 5 (shared JSON envelope).
- **Tasks:**
  - Add Android `NsdManager` mDNS/DNS-SD discovery + QR contact pairing + **Ed25519-signed SDP/DTLS fingerprint verifier** (ported from **`EXP-1`**) inside the native app; delete blind `ssl=False` bypass in `lan_peer.py` and optionally ship it as a **Docker/Raspberry Pi Local LAN Relay** for AP-isolated enterprise Wi-Fi & browsers.
- **Tests:** **2 physical Android phones on a WAN-unplugged Wi-Fi router** + MITM/replay attack script + AP-isolated relay check.
- **Acceptance Criteria:** Discovery `<2 s`, call connect `<3 s`, Opus loss `<1%`, **100%** MITM/replay/unsigned rejection, `0` outbound WAN packets.
- **Rollback:** Disable Offline LAN toggle via remote/local config flag.

## Gate 7 — Adaptive Path Selection & Telemetry
- **Dependencies:** Gate 5 & Gate 6.
- **Tasks:** Implement deterministic **Path-Selection FSM + EWMA quality monitor** (`3 s` degrade / `15 s` recover hysteresis) writing `path_transition_events` (`DOC-06`).
- **Acceptance Criteria:** Zero ping-pong flapping under simulated oscillatory 4–6% loss; explainable transition audit log on 100% of switches.

## Gate 8 — Active-Call Continuity Rescue (`IP→Backup` ARI Stasis)
- **Closes:** `DEF-13`.
- **Dependencies:** Gate 7.
- **Tasks:** Deploy production **ARI Stasis Continuity Orchestrator** (evolved from **`EXP-3`**): RTP inactivity monitor (`≥2.5 s` + `onLost`), mixing bridge comfort tone, backup leg origination (`mock-carrier` in lab), and **Asterisk CEL ingestion** into `call_legs` (`ip_billsec` vs. `carrier_billsec`).
- **Acceptance Criteria:** `≥9/10` simulated permanent IP drops keep `legA` alive with comfort chime, `0` zombie channels, exact split-leg CDR reconciliation; UI honestly labels *"Backup line connected"* (never *"seamless handover"*).

## Gate 9 — Authorized Carrier & Regulatory Track *(Externally Gated)*
- **Closes:** `DEF-18` (Public IP/geo CDR columns).
- **Hard Prerequisites (STOP until met):** Written opinion from qualified Indian telecom counsel (`DOC-07` Section 4), executed UL-VNO/NSO MOU or approved DoT Regulatory Sandbox (`G.S.R. 905(E)`) non-commercial trial order, DigiLocker eKYC integration, mandatory `112` disclosure & native dialer bypass, ≥1-year WORM CDR retention.
- **Tasks:** Populate `orig_public_ip`/`term_public_ip` in `call_sessions`, enforce `no CLIR`, run allowlisted pilot calls through licensed partner PoI.

## Gate 10 — Load, Multi-OEM & Pre-Production Security Validation
- **Dependencies:** Gates 6 & 8 (plus Gate 9 if Tier 3 included).
- **Tasks:** Complete full **20-scenario Lab Matrix** (`DOC-08`), `≥50` concurrent Opus load test (`<70%` CPU), `≥3` Android OEM Doze matrix (Xiaomi, Samsung, Pixel), 1-hr battery/RAM profiling, Linux VPS HA deployment (`Caddy` + `Kamailio` + `Asterisk` + `Coturn` + `Redis` + `Postgres`), **CERT-In empanelled VAPT**.
- **Acceptance Criteria:** All `DOC-08` Section 3 targets met, `0` Critical/High VAPT findings open, documented runbooks & backups tested via restore drill.
