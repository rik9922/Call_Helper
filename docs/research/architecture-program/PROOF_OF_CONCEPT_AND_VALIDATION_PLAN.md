# Document 08 — Proof-of-Concept Results & Validation Plan

- **Document ID:** `DOC-08` (`PROOF_OF_CONCEPT_AND_VALIDATION_PLAN.md`)
- **Stage:** Stage 2 / Gate 2 — Completed PoCs & Master 20-Scenario Lab Matrix
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

---

## 1. Completed Gate 2 PoC Summary (Real Measured Outputs)

| PoC ID | Hypothesis / Defect | Script | Evidence | Measured Result | Verdict |
| --- | --- | --- | --- | --- | --- |
| **EXP-1** | **H4 + Tier 1** (Signed LAN E2EE + MITM/replay rejection) | [exp1_signed_lan_webrtc.py](poc/exp1_signed_lan_webrtc.py) | [EV-07](evidence/EV-07_exp1_signed_lan_webrtc.txt) | `connect=36.4 ms`, `ice=completed`, `dtls=connected`, `tx/rx=(151,151)`, `peakRms=(2026.0, 2032.7)`; MITM `403 DTLS_FINGERPRINT_MISMATCH`, replay `403 NONCE_REPLAY`, unsigned `403` | **PASS** *(loopback; 2-phone WAN-unplugged pending)* |
| **EXP-3** | **H2b** (Asterisk 22.12.0 ARI Stasis bridge-swap rescue) | [exp3_ari_bridge_swap.py](poc/exp3_ari_bridge_swap.py) | [EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt) | `legB_kill→hold_tone=2.9 ms`, `→legC_stasis=4.1 ms`, `→legC_bridged=6.4 ms`, `legA_state=Up`, `0 active channels` *(real PSTN adds ~5–10 s detect+ring)* | **PASS** *(control-plane only)* |
| **EXP-4** | **H5** (UDP-blocked `turns:` TLS `:5349/tcp`) | [exp4_turn_tls_only.mjs](poc/exp4_turn_tls_only.mjs) | [EV-09](evidence/EV-09_exp4_turn_tls_only.txt) | `connectMs=127`, `TLSv1.3` (`TLS_AES_256_GCM_SHA384`), `tx/rx=(160,160)`, `lost=0`, `jitter=0 ms`, `rtt=2 ms`, `89` Coturn TLS lines | **PASS** *(LAN TLS; test `:443` on real corp Wi-Fi next)* |
| **EXP-5** | **H3b / H1** (Android HW wireless matrix + WebRTC AAR) | `adb` + `zipfile` | [EV-10](evidence/EV-10_exp5_android_hw_and_webrtc_aar.txt) | POCO F4 5G: `wifi.direct=YES`, `bluetooth_le=YES`, `hardware_keystore=41`, **`wifi.aware=NO`**; WebRTC AAR `150.7871.10` has `NetworkMonitor`, `ConnectivityManagerDelegate`, `ContinualGatheringPolicy` | **PASS** *(1 device)* |
| **EXP-6** | **DEF-03** (Atomic Postgres PSTN budget reservation) | [exp6_atomic_pstn_budget_reservation.py](poc/exp6_atomic_pstn_budget_reservation.py) | [EV-11](evidence/EV-11_exp6_atomic_pstn_budget.txt) | `20` concurrent threads vs `60 s` budget: **`ALLOWED=1 | BLOCKED=19 | OVERSPEND=0s`** (fixes `DEF-03`'s `5/5` overspend!) | **PASS** *(isolated `callhelper_test`)* |
| **EXP-2** *(Pending)* | **H1 + H2a** (Real Android Wi-Fi↔cellular `NetworkCallback` + `restartIce()`) | Planned in Gate 3/4 | Requires 2nd active network + code change | *Not yet implemented (current APK lacks `NetworkCallback`/`restartIce()` per `DEF-07`)* | **PENDING** |

---

## 2. 20-Scenario Laboratory Testing Matrix

| # | Scenario | Environment / Equipment | Status (`561148a`) | Key Metrics Required |
| --- | --- | --- | --- | --- |
| 1 | **Same Wi-Fi (LAN)** | Mac + POCO F4 5G on `192.168.1.x` | Tested (Phase 5B, `0%` loss) | Setup ms, RTT, jitter, loss |
| 2 | **Different Wi-Fi networks** | Phone hotspot / 2nd Wi-Fi + Tailscale | Tested (Phase 13, `0%` Asterisk loss) | Setup ms, RTT, jitter, loss |
| 3 | **Wi-Fi without internet (WAN unplugged)** | Physical router w/ WAN cable pulled + 2 phones | **Partially tested** (`EV-07` loopback only) | Discovery ms, MITM reject, 0 WAN pkts |
| 4 | **Wi-Fi with captive portal** | Test router w/ HTTP redirect portal | Not tested | `NET_CAPABILITY_VALIDATED` detection |
| 5 | **Mobile data (4G/5G)** | Active data SIM on 2nd device | Not tested | Setup ms, RTT, jitter, relay % |
| 6 | **CGNAT** | Indian ISP/mobile carrier (`100.64.0.0/10`) | Partial (Tailscale CGNAT `EV-09`/Ph 13) | Candidate pair, relay success |
| 7 | **Symmetric NAT** | `iptables`/two-NAT router lab | Simulated (`iceTransportPolicy=relay`) | Relay success, setup ms |
| 8 | **Restricted UDP (TCP/443 only)** | Firewall blocking all UDP & non-443 TCP | Partial (`EV-09` `:5349/tcp` TLS) | `turns:` `:443` connect ms, loss |
| 9 | **TURN-only connectivity** | `iceTransportPolicy="relay"` | Tested (Phase 8 & `EV-09`, `0%` loss) | Relay bytes, RTT overhead |
| 10 | **IPv6 dual-stack** | IPv6-only / dual-stack test AP | Not tested | Happy Eyeballs, AAAA/ICE pair |
| 11 | **Wi-Fi → Mobile data** | Active call while walking off Wi-Fi | Not tested (needs SIM + `EXP-2`) | Median/p95 gap ms, survival % |
| 12 | **Mobile data → Wi-Fi** | Active call entering Wi-Fi | Not tested | Gap ms, thrash count |
| 13 | **Wi-Fi disconnect mid-call** | `adb shell svc wifi disable` / re-enable | Tested on Chrome (`10,236 ms`); **NOT on APK** | Recovery ms, hangup rate |
| 14 | **Control-API restart mid-call** | `docker compose restart control-api` | Observed `#210` stuck `ROUTED`! | Reaper clears stuck `ROUTED`; audio stays up |
| 15 | **PBX (`asterisk-core`) restart** | `docker compose restart asterisk-core` | Not systematically tested | Re-reg time, `0` zombie state |
| 16 | **Android process kill (swipe/OOM)** | `am force-stop` / `kill` + incoming call | Tested in Phase 15 Deep Doze (`767 ms`) | Wake ms, call answer % |
| 17 | **FCM delayed / unavailable** | Block `fcm.googleapis.com` + incoming call | Tested fail-open in pytest only | Failover latency to backup/unavail |
| 18 | **Device reboot** | `adb reboot` → incoming call | Not tested | Post-boot push token & reg |
| 19 | **Concurrent calls (load)** | 10–50 concurrent Opus SIPp/Playwright calls | Not tested (`DEF-03` 5/20 tested on API only) | CPU/RAM, MOS/loss, DB pool |
| 20 | **Multiple Android OEMs** | Xiaomi MIUI, Samsung OneUI, Pixel, API 26–32 | **1 OEM only (POCO F4 5G Android 14)** | Background kill %, Ed25519 API 26–32 |

---

## 3. Quantitative Acceptance Criteria (Targets vs. Current Evidence)

> **Strict Separation:** *Targets* are proposed pre-production gates — **never** claimed as achieved unless measured.

| Metric | Proposed Target (Gate 10) | Current Measured Lab Evidence | Status |
| --- | --- | --- | --- |
| Call setup success rate (IP, same/diff Wi-Fi) | `≥99.0%` (over 100 calls) | 100% across small lab runs (`n<30`) | Insufficient sample |
| Call setup time (p50 / p95, Tier 2 IP) | `≤2.0 s / ≤4.0 s` | ~`1–4 s` local; `~6.3 s` forced TURN | Needs 100-call bench |
| Incoming-call delivery (Deep Doze, 3+ OEMs) | `≥95%` within `8 s` | `767 ms` wake→REGISTER (1 OEM only!) | Needs multi-OEM |
| Bidirectional Opus audio success / loss | `≥99.5%` / `<1.0%` loss (LAN/broadband) | `0%`–`1.45%` on POCO F4 5G & Web | Meets target on lab |
| `IP→IP` active-call recovery (p50 / p95) | `≤1.5 s / ≤3.5 s` | `10.2 s` Chrome DHCP; **APK not impl.** | **FAIL (gap)** |
| `IP→PSTN` zero-drop ARI rescue gap | `≤10 s` w/ comfort tone (`≥90%` survival) | `6.4 ms` ARI control only (`EV-08`) | Needs full SIP/RTP test |
| Opus RTT / Jitter (same Wi-Fi / TURN) | RTT `<50 ms` / Jitter `<20 ms` | `1–21 ms` RTT, `0–19 ms` jitter (`0–2 ms` `EV-09`) | Meets target on lab |
| CPU / RAM / Battery (1 hr idle + 15 min call) | Idle `<2%/hr` battery; `<150 MB` RAM | **Not measured** | Not tested |
| Concurrent call capacity (1 small VPS) | `≥50` concurrent Opus calls (`<70%` CPU) | **Not measured** | Not tested |
| Security authz / budget overrun | `0` cross-account leaks, `0` budget overruns | **`DEF-01` & `DEF-03` OPEN** (`EV-02`, `EV-03`) | **FAIL (fix Gate 4)** |
| Crash-free sessions (API 26–36) | `≥99.5%` | API 26–32 static crash risk (`DEF-08`) | **FAIL (fix Gate 4)** |

---

## 4. Standardized Experiment Result Capture Template

```markdown
### Test Run: <EXP-ID> — <Short Title>
- **Date/Time (UTC):** YYYY-MM-DDTHH:MM:SSZ
- **Git Commit:** <sha>
- **Hardware / OS / Build:** <model, Android API, APK version, server image tags>
- **Network Topology:** <exact AP/ISP/NAT/firewall/WAN state>
- **Procedure:** <exact reproducible commands>
- **Raw Artifact Path:** evidence/<file>.txt
- **Metrics:** setup_ms=, gap_ms=, rtt_ms=, jitter_ms=, loss_pct=, cpu_pct=, ram_mb=, battery_mah=
- **Expected vs. Actual:** ...
- **Verdict:** PASS | FAIL | INCONCLUSIVE
- **Limitations & Contradictions:** <preserve raw contradictions>
```
