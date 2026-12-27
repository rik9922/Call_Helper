# Call_Helper — Gate 10 Validation & Full Phase/Gate Re-Verification Report

- **Date (UTC):** 2026-12-27
- **Baseline:** `28ba591` (`main`), following tags `v1.1.0-gate4-foundation` → `v1.5.0-gate8-ari-rescue`
- **Hardware Under Test:** macOS Apple Silicon (OrbStack `linux/arm64`, 9 containers) + SIM-less **POCO F4 5G** (`22021211RI`, Android 14, `gsm.sim.state=ABSENT,ABSENT`, Wi-Fi `192.168.1.37`)
- **Mode Flags:** `TRUNK_MODE=mock`, `PUSH_PROVIDER=disabled`, `NETWORK_MODE=lan` (₹0 local stack, zero SMS OTP)

---

## 1. Full Re-Verification Matrix (Phases 0–17 & Gates 4–8)

| Area | Verification Command / Script | Result | Raw Evidence |
|---|---|---|---|
| **Phase 0 / TLS & Env** | `openssl x509` SAN + `git ls-files` secrets | **PASS** | SAN covers `localhost`, `127.0.0.1`, `192.168.1.38`, `100.108.98.67`; `0` tracked secrets |
| **Phase 1 SIP Lab** | `verify_phase1_sip.py` + `kamailio -c` | **PASS (4/4)** | `config file ok`; REGISTER `1001`/`1001-sip`/`1002-sip` `200 OK`; IP `200 OK`; Carrier `200 OK` & `486 Busy Here` |
| **Phase 2 / Gate 4 Control API** | `control-api-test pytest -q` + `pip-audit` | **PASS (54/54)** | `54 passed, 1 warning in 1.39s`; `No known vulnerabilities found` (`0` CVEs) |
| **Phase 3 / 4.5 WebRTC** | `eslint`, `tsc`, `npm audit`, `webrtc-call-test.mjs` | **PASS (7/7)** | `0` lint/TS/audit issues; `1001↔1002` `rtt=0-1ms` `loss=0%`; `+919800000001` `₹0.0000`; dynamic `1004`; Ed25519 UI; `0` console errors |
| **Phase 5A / Gate 6 Offline LAN** | `lan_peer.py --selftest`, `test_lan_webrtc.mjs`, `test-gate6-offline-lan.mjs` | **PASS** | Python TLS `75.7 ms`, **6/6** attacks `403`; 2-browser `0` WAN requests; POCO F4 ↔ Mac zero `adb reverse`, discovered `1,638 ms`, **8/8** attacks `403`, call `1,637 ms`, `0` lost, `0` Asterisk channels |
| **Phase 6 Auto-Failover** | `test-phase6-failover.mjs` | **PASS (3/3)** | A: `ROUTE_FREE_IP` (`0%` loss, `₹0.0000`, CDR `335`); B: `ip_online=false` via `ContactStatusChange`, `failover_ms=11 ms` (`0%` loss, `₹0.0292`, CDR `336`); C: `ROUTE_MOCK_CARRIER` (CDR `337`) |
| **Phase 7 Guest Link** | `test-phase7-guest-link.mjs` | **PASS** | `975 ms` load, `5,993 ms` connect, `0%` loss, `ROUTE_GUEST_WEB_IP` (`₹0.0000`, CDR `333`), `guest_*` purged, HTTP `410` |
| **Phase 8 TURN Relay** | `test-phase8-turn-relay.mjs` | **PASS** | `setup=6,330 ms`; both sides `relay ↔ host` via `turn:192.168.1.38:3478`, `0%` loss, `59` Coturn log lines (`CREATE_PERMISSION`, `CHANNEL_BIND`, relay usage) |
| **Phase 9 PSTN Guardrails** | `verify_pstn_trunk.py` | **PASS** | `trunk_mode=mock`, `L(${LIMIT_MS})`, `sub-check-pstn-allowlist`, `Hangup(21)`, `rtp_timeout=30` |
| **Phase 10 Native Android APK** | `./gradlew lintDebug assembleDebug` + `test-android-apk-locked-ring.mjs` | **PASS** | Build **`749 ms`**; woke locked phone in **`564 ms`** (`Dozing → Awake`), Core-Telecom registered (`voip=true`), `rtt=0ms`, `loss=0%`, CDR `339` (`ROUTE_FREE_IP`, `6s`, `₹0.0000`) |
| **Phase 11 Economics** | `economics_model.py` + `test_economics_model.py` | **PASS (6/6)** | `6 passed in 0.02s` |
| **Phase 12–17 Security** | `test_security_phase17.py` + Edge `:8444` + Proxy checks | **PASS** | Unauth Kamailio `INVITE` → `403 Forbidden` (`0` ch); `15060/8089/5060/8080` strictly `127.0.0.1`; Caddy `:8444` `/health=200` `/route/resolve=404`; Web proxy `/continuity/status=404` |
| **Gate 5 & 7 Resilience/FSM** | `test-gate5-android-resilience.mjs` | **PASS** | Zero `adb reverse`; Early `CANCEL` **`101 ms`**; `ICE_RESTART_COMPLETE` **`3,674 ms`** (`9,958 ms` total); `tx=650 rx=148`; CDR `341` (`ANSWERED`, `13s`, `₹0.0000`); strict FIFO `path_transition_events` |
| **Gate 8 ARI Continuity (`DEF-13`)** | `test_gate8_ari_rescue_trials.py` + `test-gate8-ari-rescue.mjs` | **PASS (10/10 + HW)** | Stress: **`10/10 PASS`**, `avg_rescue_ms=13.1`, `max_rescue_ms=17`, `0` ch. Real POCO F4: permanent Wi-Fi kill → `"Backup line connectedARI Rescue · 21 ms"` in **`2,941 ms`**, `deltaRx=+57`, CDR `352` (`ip_webrtc 5s ₹0.0000` + `pstn_fallback 1s ₹0.0058`), full CEL + `ARI_RESCUE` FSM row, `0` ch |

### Issues Found & Fixed During Re-Verification (`28ba591`)
1. **ARI codec mismatch on `legB`/`legC`:** Originating `PJSIP/1002` from ARI without `formats` offered `ulaw,alaw,opus` against an Opus `legA` on ARM64 Debian (no `codec_opus.so`), causing an unnecessary re-INVITE during Phase 10 locked-screen answer. Fixed by passing `formats="opus"` on PJSIP `legB`/`legC` originates when `legA` negotiates Opus.
2. **Stale Phase 8 & 10 test scripts:** Updated `test-phase8-turn-relay.mjs` (`DELETE /api/auth/session` + close extra tabs) and `test-android-apk-locked-ring.mjs` (`MainActivity --es debug_action` instead of direct `start-foreground-service` on `exported="false"` service).
3. **Observability:** Added `reachable_contacts` to `GET /api/v1/continuity/status` and confirmed live `ContactStatusChange` tracking.

---

## 2. Gate 10 Benchmarks — Load, Chaos, Backup/Restore DR & Device Footprint

### 2.1 50-Concurrent-Call Load & API Burst (`test_gate10_load_50_concurrent.py`)
- **Scope note:** Uses `50` simultaneous `Local/601@from-internal ↔ 600@from-internal` calls (`100` active channels, `0` external RTP ports). External PJSIP/WebRTC SRTP load testing requires expanding `rtp.conf` beyond `10000-10099` (`>200` ports) on the Linux HA VPS.
- **Originate:** **`50/50 ok`** in **`1,078.7 ms`** (`peak_channels=100`, `sustained_calls=100` after `10 s`, `post_teardown_channels=0`)
- **Concurrent API burst (50 parallel `/api/v1/route/resolve`):** **`50/50 HTTP 200`**, `p50=40.3 ms`, `p95=47.6 ms`, `max=48.1 ms`
- **Peak-load container footprint:**

| Container | CPU % (multi-core) | Memory Usage | % of 7.85 GiB |
|---|---:|---:|---:|
| `callhelper-asterisk-core` | `140.81%` | `88.68 MiB` | `1.10%` |
| `callhelper-control-api` | `0.16%` | `89.66 MiB` | `1.12%` |
| `callhelper-kamailio` | `0.11%` | `27.51 MiB` | `0.34%` |
| `callhelper-postgres` | `0.05%` | `69.40 MiB` | `0.86%` |
| `callhelper-redis` | `0.51%` | `12.08 MiB` | `0.15%` |
| `callhelper-coturn` | `0.02%` | `16.57 MiB` | `0.21%` |
| `callhelper-edge` | `0.00%` | `20.36 MiB` | `0.25%` |

### 2.2 Chaos & Recovery Drills (`test_gate10_chaos_and_backup_drill.py`)
- **Scenario 14 (`control-api` restart + stale-`ROUTED` reaper):** **PASS** — `health_ms=510.0`, `ari_reconnect_ms=1,023.4`, synthetic 15-min stale row reaped to `FAILED|true`.
- **Scenario 15 (`asterisk-core` restart + automatic ARI reconnect):** **PASS** — `asterisk_ready_ms=2,569.0`, `ari_auto_reconnect_ms=2,595.6` (zero manual restart), `verify_phase1_sip.py` passed immediately afterward.

### 2.3 PostgreSQL Backup & Restore DR Drill
- **Result:** **PASS** — `dump_bytes=213,667`, `restore_ms=701.4`, **`9/9` tables exact match**:
  `subscribers=3`, `virtual_numbers=12`, `private_enum_records=12`, `call_detail_records=241`, `call_sessions=29`, `call_legs=33`, `call_cel_events=106`, `path_transition_events=14`, `alembic_version=1`.

### 2.4 Real Android Memory Footprint (POCO F4 5G)
- `dumpsys meminfo com.callhelper.wifiphone`: **`TOTAL PSS: 77,277 KB (~75.5 MiB)`**, `TOTAL RSS: 167,296 KB (~163.4 MiB)`, `SWAP PSS: 4,980 KB` *(meets `<150 MiB` PSS target)*.

---

## 3. Linux VPS HA Bundle (`infra/deploy-linux-ha/`)
- [docker-compose.ha.yml](../../infra/deploy-linux-ha/docker-compose.ha.yml) — validated with `docker compose config` (`HA_COMPOSE_OK`); Asterisk `:8088`/`:8089` strictly internal, `WEB_CONCURRENCY=2`, native Linux IPs for Kamailio `pike`/`fail2ban`.
- [Caddyfile.prod](../../infra/deploy-linux-ha/Caddyfile.prod) — public WebPKI TLS 1.3, HSTS, strict endpoint allowlist (blocks `/route/resolve`, `/cdrs/complete`, `/continuity/*`, `/push/*`).
- [RUNBOOK_BACKUP_AND_RECOVERY.md](../../infra/deploy-linux-ha/RUNBOOK_BACKUP_AND_RECOVERY.md) — WORM backup/restore, `rotate_sip_keys.py` procedure, rollback, and pre-CERT-In VAPT checklist.

---

## 4. Phase 5B / 14 Re-Verification & Gate 9 Software Compliance Prep (`v1.7.0-gate9-compliance-prep`)
- **Phase 5B (`android-real-device-call-test.mjs` on POCO F4 5G `22021211RI`, Android 14, `ABSENT,ABSENT`):** **4/4 PASS** (updated cookie-session cleanup + Gate 8 ARI rescue acceptance on Test 4):
  - Test 1 (`1001 -> 1002`, `ROUTE_FREE_IP`): `ice=connected`, `audio/opus`, `rtt=1ms/25ms`, `loss=0%`, CDR `361` `billsec=6`, `₹0.0000`.
  - Test 2 (`1002 -> +919800000001`, `peered_voip`): `ice=connected`, `audio/opus`, `rtt=13ms`, `loss=0%`, CDR `362` `billsec=5`, `₹0.0000`.
  - Test 3 (`1002 -> +919999000001`, CLI switch to `1002` + restore): `ice=connected`, `audio/opus`, `rtt=15ms`, `loss=0%`, CDR `363` `billsec=5`, `₹0.3500/min`.
  - Test 4 (`svc wifi disable 2s -> enable`): Gate 8 ARI continuity rescued `legA` in **`18 ms`** (`MIDCALL_IP_LOSS_ARI_RESCUE -> ROUTE_FAILOVER_CARRIER`), CDR `364` `ANSWERED`, `billsec=6`.
- **Phase 14 (`test-phase14-pstn-guardrails.mjs` strictly against local `mock-carrier` `172.28.0.40:5060`):** **4/4 PASS** (`infra/.env` restored to `TRUNK_MODE=mock` immediately afterward):
  - UI badge `"Live PSTN (Allowlist Protected)"`, non-allowlisted `+919999888877` API `403` (CDR `365`) & `+919999000003` live SIP block (CDR `366`).
  - Direct allowlisted `ROUTE_REAL_PSTN` (`+919999000001`, CDR `367`, `billsec=6`, `₹0.0350`), IP-OFF failover (`+918000001002 -> +919999000002`, CDR `368`, `failover_ms=14ms`, `real_pstn=true`, `billsec=6`).
  - Hard cutoff `Dial(..., L(15000))` (`config.py` enforces `ge=15`) auto-terminated without hanging up after **`15,026 ms`** (CDR `369`, `billsec=15`, `0` active channels).
- **Phase 15 (`test-phase15-fcm-deep-doze.mjs`):** Updated cookie-session cleanup (`DELETE /api/auth/session`); `PUSH_PROVIDER=disabled` retained as local default.
- **Gate 9 Software Compliance Controls (100% local, ₹0):**
  - **`DEF-18` (`orig_public_ip` / `term_public_ip`):** Kamailio stamps `X-CallHelper-Source-IP: $si` after `EDGE_HARDEN`; Asterisk passes `orig_ip` to `/api/v1/route/resolve` and ARI; `_resolve_term_ip()` reads in-memory ARI `ContactStatusChange` IPs (fixed nonexistent `ps_contacts` SQL query). Live proof: **9/9** post-change CDRs (`370`–`378`) populate `orig_public_ip` (`172.28.0.1` via OrbStack NAT), **7/9** populate `term_public_ip` (`172.28.0.40`, `172.28.0.70`, `127.0.0.1`; WebRTC `.invalid` contacts without `via_addr` remain `NULL`).
  - **DoT `no CLIR`:** `resolve_caller_cli()` forbids `"anonymous"` / `"restricted"` / `"private"` / `"withheld"` (HTTP `403 CLIR_FORBIDDEN` / Asterisk `ROUTE_CLIR_BLOCKED`).
  - **Emergency `112` Safety:** Blocked in `control-api` (`ROUTE_EMERGENCY_NATIVE_REQUIRED`, zero CDR rows), Asterisk dialplan (`[from-internal]` & `[from-guest]`), `web-dialer` (`data-testid="emergency-112-banner"`, `Call Now` disabled), and Android APK (`Intent.ACTION_DIAL` native dialer handoff + `lintDebug assembleDebug` installed on POCO F4 5G).
  - **DPDP Act 2023 & WORM CDR CLI:** Alembic `0007_gate9_compliance_prep` (`subscriber_consents`), `GET/POST /api/v1/auth/consent`, row-scoped `GET /api/v1/auth/export`, and `python -m app.export_worm_cdrs` (`WORM_VERIFY_OK records=263 orig_ip=9 term_ip=7 sha256=5b64b0d010bfa542...`).
- **Full Regression at `v1.7.0-gate9-compliance-prep`:** `pytest` **`60/60`** (`1.44s`), `kamailio -c` OK, `verify_phase1_sip.py` **`4/4`**, `verify_pstn_trunk.py` PASS, `test_security_phase17.py` PASS, `web-dialer` `eslint`+`tsc` PASS, `webrtc-call-test.mjs` **`7/7`**, `test_gate8_ari_rescue_trials.py` **`10/10`** (`avg=15.9ms`, `max=21ms`), Android `lintDebug assembleDebug` PASS.

---

## 5. Full Re-Verification & Gate 9 Privacy & Compliance UI (`v1.8.0-full-reverified`)
- **Log Bug Fixes:**
  - `control-api/app/ari_continuity.py`: guarded `PJSIP_HEADER` / `CHANNEL(pjsip,remote_addr)` behind `is_pjsip` (`ch["name"].startswith("PJSIP/")`) — reduced `asterisk-core` `"This function requires a PJSIP channel"` errors to **`0`**.
  - `infra/kamailio/kamailio.cfg`: added `wsactive` `htable`, `event_route[websocket:closed]`, and `480` fast-fail for closed `;transport=ws` contacts (reduced stale `OPTIONS` spam; `10` transient race warnings observed over 10m window during abrupt disconnects / reused `wsmap` port).
- **New `web-dialer` Compliance UI (`ComplianceView.tsx` + `DialerApp.tsx` + `test-gate9-compliance-ui.mjs`):** **4/4 PASS** (`112` banner + disabled `Call Now`, DPDP consent grant + audit table, DPDP Section 11 export `account=1001, consents=1, cdrs=259, orig_ip_populated=20, password_hash=absent`, `0` console/page errors); `eslint` + `tsc` PASS.
- **Complete Re-Verification Battery:**
  - Core/Security/Econ: `HA_COMPOSE_OK`, `control-api` pytest **`60/60`** (`1.45s`), economics **`6/6`**, `verify_phase1_sip.py` **`4/4`**, `verify_pstn_trunk.py` PASS, `test_security_phase17.py` PASS.
  - Offline LAN / Gate 6: Python `--selftest` PASS (`6/6` `403`, RMS `~1684`), 2-browser Playwright PASS (`0` WAN), POCO F4 5G ↔ Mac zero `adb reverse` (`941 ms` disc, `8/8` `403`, `1,658 ms` call, `227/223` pkts, `219` decoded frames, `0` Asterisk ch; quiet room mic `peakRms=5`).
  - WebRTC & Chrome CDP: `webrtc-call-test.mjs` **`7/7`**, Phase 6 **`3/3`** (`failover_ms=15ms`), Phase 7 Guest Link (`632 ms`, `5,832 ms` connect, CDR `418` `orig_public_ip=172.28.0.1`, `410`, purged), Phase 8 Forced TURN Relay (`setup=6,252ms`, BOTH `relay ↔ host`, `0%` loss, `53` Coturn lines).
  - Native Android APK (zero `adb reverse`): Phase 10 (`622 ms` wake, Core-Telecom `voip=true`, CDR `414`), Gate 5/7 (`CANCEL 132 ms`, `ICE_RESTART 3,710 ms`, CDR `416`), Gate 8 live POCO F4 rescue (`2,912 ms` wall / `20 ms` swap, `"Backup line connected"`, CDR `417`, `ip 5s ₹0.0000` + `fb 1s ₹0.0058`), Gate 8 10-trial **`10/10`** (`avg=15.9ms`, `max=22ms`).
  - Gate 10: 50-call load **`50/50`** (`1,050.5 ms`, `100` ch, API `p50=41.6ms, p95=47.0ms, max=47.6ms`), Chaos/DR Scenarios 14 (`512.8ms`/`1,124.3ms`) & 15 (`2,494.0ms`/`2,543.1ms`, `sip_reverify=PASS`), Postgres DR **`9/9`** tables exact match (`248,043 B`, `756.1ms`), POCO F4 PSS **`105.3 MiB`** (`107,804 KB`).
  - `DEF-18` `call_sessions` live proof: `cs_ari_e8ae97ce814b`, `f9cc45bddf88`, `c401de25e271` all populate `orig_public_ip=172.28.0.1` and `term_public_ip=172.28.0.20`.

---

## 6. Master Verifier, Dead-WS `tcpops` Closure & Android DPDP Parity (`v1.9.0-master-verifier`)
- **Kamailio `tcpops.so` Closure (`infra/kamailio/kamailio.cfg`):** Added `wsconid` `htable`, `tcp_conid_alive`, `set_forward_no_connect()` on out-of-dialog (`Route 0`) and in-dialog (`has_totag()`) WebSocket routes, silent drop on dead-WS `OPTIONS` (so Asterisk `qualify` genuinely marks stale contacts `Unavail`), and `480` fast-fail on dead-WS `INVITE`/`BYE` — achieved **`KAM_VIA_ERRS=0`** over the full container lifetime.
- **Asterisk & SIP Hygiene (`infra/asterisk-core/config/extensions.conf`, `infra/scripts/verify_phase1_sip.py`):** Replaced `ExecIf` `DIAL_TARGETS` assignments with safe `GotoIf` + clean `PJSIP/${DIAL_TARGET}` (avoiding Asterisk `sip:` colon splitting and `.invalid` URI `cause=34`), and added RFC 3261 `Expires: 0` unregister teardown in `verify_phase1_sip.py`.
- **Native Android APK DPDP Parity (`mobile-app/android/`):** Added `ConsentRecordItem` / `DpdpExportSummary` (`Models.kt`), `getConsents()` / `recordConsent()` / `exportMyDataSummary()` (`ControlApiClient.kt`), and `PrivacyComplianceCard` (`MainActivity.kt`); `./gradlew lintDebug assembleDebug` passed and installed onto POCO F4 5G (`Success`).
- **One-Command Master Regression Harness (`infra/scripts/verify_all_gates.py --mode=fast`):** **`13/13 PASS`** (`9/9` healthy, `60/60` control-api, `6/6` economics, `verify_phase1_sip`, `verify_pstn_trunk`, `test_security_phase17`, Offline LAN selftest, `eslint`/`tsc`, `webrtc-call-test` `7/7`, Gate 9 Compliance UI `4/4`, Gate 8 ARI `10/10` `avg=14.7ms / max=16ms`, `WORM_VERIFY_OK records=322 orig_ip=68 term_ip=53`, `0 ch, 0 stuck, mock, ast_err=0, kam_via=0, secrets clean`).

---

## 7. Release Candidate Consolidation (`v2.0.0-release-candidate`)
- **CI Hardening (`.github/workflows/ci.yml`):** Added Phase 11 economics pytest, Next.js production `npm run build`, `--audit-level=high` `npm audit`, and Linux HA `docker-compose.ha.yml` validation.
- **Docs Updated:** Refreshed [README.md](../../README.md) and [architecture-program/README.md](architecture-program/README.md) to reflect all 9 services, Gates 4–10 + Gate 9 local compliance controls, and one-command verification.
- **Production Web Build:** `cd web-dialer && npm run build` succeeded cleanly (Next.js 16.5.3 Turbopack, `592 ms` compile, `1,288 ms` TypeScript, static + dynamic routes verified).
- **Full Master Verifier (`python3 infra/scripts/verify_all_gates.py --mode=full`):** **`18/18 PASS`** in `2m54s` (`9/9` healthy, `60/60` control-api, `6/6` economics, `verify_phase1_sip`, `verify_pstn_trunk`, `test_security_phase17`, Offline LAN Python & 2-Browser Playwright, `eslint`/`tsc`, `npm audit` `0` vulns, Android `lintDebug assembleDebug`, `webrtc-call-test` `7/7`, Gate 9 Compliance UI `4/4`, Gate 8 ARI `10/10` `avg=14.8ms / max=17ms`, `WORM_VERIFY_OK records=329 orig_ip=75 term_ip=58`, Gate 10 `50/50` Load Bench, Gate 10 Chaos & DR Drill, and Final Hygiene `0 ch, 0 stuck, mock, ast_err=0, kam_via=0, secrets clean`).

---

## 8. Observability, Android JVM Unit Tests & Full-Lifetime Log Closure (`v2.1.0-observability-and-android-tests`)
- **Full-Lifetime Asterisk Channel-Type Guard (`infra/asterisk-core/config/extensions.conf`):** Guarded `PJSIP_HEADER(read,...)`, `CHANNEL(pjsip,remote_addr)`, and `CHANNEL(pjsip,call-id)` in `[sub-smart-route]` behind `GotoIf($["${CHANNEL(channeltype)}" != "PJSIP"]?non_pjsip_hdrs)`. Recreated `callhelper-asterisk-core` and upgraded `verify_all_gates.py` Check 18 to inspect the **full container log lifetime** — verified `ast_err=0`, `ast_warn=0`, and `kam_via=0`.
- **Internal Operational Metrics (`GET /api/v1/metrics` in `control-api/app/main.py`):** Protected strictly by `X-Internal-Token` (`401` unauthenticated and `401` for subscriber JWTs; NOT proxied by `web-dialer/next.config.ts`). Supports `format=json` and `format=prometheus` (`text/plain; version=0.0.4`) exposing route-tier counts, `ip_offload_ratio_pct`, 24h `orig_public_ip` coverage, daily PSTN budget usage, active subscribers/push tokens/DPDP consents, and live ARI status with zero PII or secrets. Covered by `control-api/tests/test_metrics_endpoint.py` (`control-api` pytest now **`63/63 PASS`**).
- **Native Android JVM Unit Test Suite (`mobile-app/android/app/src/test/`):** Added shared `EmergencyGuard.kt` (deduplicated across `CallForegroundService.kt` and `MainActivity.kt`) and 3 pure-JVM JUnit test suites (`AdaptivePathFsmTest`, `EmergencyGuardTest`, `LanCryptoCanonicalTest`, **`10/10 PASS`**). Caught and fixed an edge case in `EmergencyGuard.normalize()` where `+911` was prematurely truncated by `removePrefix("+91")`; now wired into both `.github/workflows/ci.yml` and `verify_all_gates.py`.
- **Master Verifier `--with-android` Mode (`infra/scripts/verify_all_gates.py`):** Added `15b. Internal Metrics Endpoint`, full-lifetime Asterisk log checks, Android JVM unit tests, and `--with-android` live POCO F4 5G suite (`A0`–`A4`, zero `adb reverse`, fixed `A4` script path to `web-dialer/scripts/test-gate8-ari-rescue.mjs`).
- **Full Master Verifier (`python3 infra/scripts/verify_all_gates.py --mode=full --with-android`):** **`24/24 PASS`** in `4m15s` (`9/9` healthy, `63/63` control-api, `6/6` economics, `verify_phase1_sip`, `verify_pstn_trunk`, `test_security_phase17`, Offline LAN Python & 2-Browser Playwright, `eslint`/`tsc`, `npm audit` `0` vulns, Android JVM tests + `lintDebug` + `assembleDebug`, `webrtc-call-test` `7/7`, Gate 9 Compliance UI `4/4`, Gate 8 ARI `10/10` `avg_rescue_ms=14.7 / max_rescue_ms=18`, `WORM_VERIFY_OK records=352 orig_ip=98 term_ip=73 sha256=575b7b02656ce3a7...`, `15b. Internal Metrics Endpoint` `offload=60.92%, orig_ip_24h=37.26%, ari=1`, `A0`–`A4` live POCO F4 5G hardware checks zero `adb reverse`, Gate 10 `50/50` Load Bench, Gate 10 Chaos & DR Drill, and Final Hygiene `0 ch, 0 stuck, mock, ast_err=0, ast_warn=0, kam_via=0, secrets clean`).

---

## 9. Complete 27-Check Master Verifier, `+911` Emergency Fix & Web Unit Tests (`v2.2.0-full-suite-verified`)
- **`+911` Emergency Guard Fix (`control-api/app/numbering.py`, `web-dialer/src/lib/emergency.ts`, `DialerView.tsx`):** Fixed premature `"+91"` stripping on 4-character `"+911"` (`len(compact) >= 6` / `compact.length >= 6`), matching Android's `EmergencyGuard.kt`. Expanded `test_gate9_compliance_prep.py` and added Node 22 native TypeScript unit tests (`web-dialer/src/lib/__tests__/emergency.test.ts`, wired into `package.json` `npm test`, `.github/workflows/ci.yml`, and `verify_all_gates.py` Check 9; enabled `"allowImportingTsExtensions": true` in `tsconfig.json`).
- **Asterisk Startup Warning Closure (`infra/asterisk-core/config/extensions.conf`, `modules.conf`):** Replaced `[from-kamailio]` `_.` wildcard with explicit `_X.`, `_[a-zA-Z].`, and `_+.` reject patterns and added `noload` entries for deprecated `res_adsi.so`, `app_adsiprog.so`, and `app_getcpeid.so`. Verified `AST_WARN_COUNT=0` across the full container log lifetime (now enforced in Check 18).
- **Master Verifier `--with-android-cdp` Mode (`infra/scripts/verify_all_gates.py`):** Added Chrome-CDP hardware verification (`C1` Phase 6 Auto-Failover `3/3`, `C2` Phase 7 1-Tap Guest Link, `C3` Phase 8 Forced Coturn TURN Relay) with dynamic free CDP port selection (`9223+` so Desktop Chrome on `9222` is never disturbed), `am force-stop com.callhelper.wifiphone` + `/json/list` page-target wait before `C1`–`C3`, and strict `try ... finally` tunnel teardown (`adb reverse --remove-all` + `adb forward --remove tcp:<port>` + `svc power stayon false`).
- **Full Master Verifier (`python3 infra/scripts/verify_all_gates.py --mode=full --with-android --with-android-cdp`):** **`27/27 PASS`** in `7m21s` (`9/9` healthy, `63/63` control-api, `6/6` economics, `verify_phase1_sip`, `verify_pstn_trunk`, `test_security_phase17`, Offline LAN Python & 2-Browser Playwright, `eslint`/`tsc`/`npm test`, `npm audit` `0` vulns, Android JVM tests + `lintDebug` + `assembleDebug`, `webrtc-call-test` `7/7`, Gate 9 Compliance UI `4/4`, Gate 8 ARI `10/10` `avg_rescue_ms=15.1 / max_rescue_ms=19`, `WORM_VERIFY_OK records=399 orig_ip=145 term_ip=104 sha256=3de179e7752dc98d...`, `15b. Internal Metrics Endpoint` `offload=61.18%, orig_ip_24h=46.77%, ari=1`, `A0`–`A4` native POCO F4 5G HW zero `adb reverse`, `C1`–`C3` Chrome-CDP HW incl. Phase 6 `3/3`, Phase 7 `HTTP 410` + `guest_*` purge, Phase 8 Coturn TURN relay, Gate 10 `50/50` Load Bench, Gate 10 Chaos & DR Drill, and Final Hygiene `0 ch, 0 stuck, mock, ast_err=0, ast_warn=0, kam_via=0, secrets clean`).

---

## 10. Honestly Remaining External / Multi-Hardware Gates
- **Gate 9 (Commercial PSTN / UL-VNO Activation):** Externally gated — software controls are prepped locally, but live commercial interconnect requires written Indian telecom counsel opinion, executed UL-VNO/NSO MOU or DoT Sandbox `G.S.R. 905(E)` order, DigiLocker eKYC, and ≥1-year WORM CDR archival hosting.
- **Multi-OEM Doze Matrix:** Currently verified on 1 physical OEM (POCO F4 5G, Android 14). Samsung OneUI, Pixel, and Android 8–12 (API 26–32) physical devices still needed before public release.
- **1-hour battery soak & WAN-unplugged 2nd physical phone:** Requires a second physical Android handset and dedicated 1-hr measurement window.
- **External SRTP 50-call WebRTC load & CERT-In empanelled VAPT:** Requires Linux HA VPS deployment with expanded RTP port range (`10000-10400`).
