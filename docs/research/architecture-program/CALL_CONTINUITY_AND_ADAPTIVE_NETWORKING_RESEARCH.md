# Document 06 — Call Continuity & Adaptive Networking Research

- **Document ID:** `DOC-06` (`CALL_CONTINUITY_AND_ADAPTIVE_NETWORKING_RESEARCH.md`)
- **Stage:** Stage 2 / Gate 2 — Adaptive Path Selection & Active-Call Continuity Design
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

---

## 1. Deterministic Adaptive Path-Selection Engine (H1)

**Design Principle:** Real-time call path selection uses a **deterministic finite state machine (FSM) + EWMA metric windows** (`<50 ms`, explainable, auditable) — **never** an LLM/ML model inside the switching loop.

### Path Candidate Hierarchy & Policy Inputs

| Priority | Path Tier | Cost / Min | Reachability Signal | Min Quality Gate | Security Requirement |
| --- | --- | --- | --- | --- | --- |
| **1** | **Offline LAN Direct (`iceServers=[]`)** | ₹0.00 | Same subnet mDNS/NSD hit + direct TCP/TLS probe `<150 ms` | Loss `<3%`, RTT `<100 ms` | Ed25519-signed DTLS fingerprint (`EXP-1`) |
| **2** | **Online Direct IP / P2P / Private ENUM** | Infra only | `ROUTE_FREE_IP` + ICE `host`/`srflx` pair | Loss `<5%`, RTT `<300 ms` | TLS/WSS + DTLS-SRTP |
| **3** | **TURN Relay (`udp` → `turns:443/tcp`)** | Egress bw | ICE `relay` pair via Coturn | Loss `<5%`, RTT `<400 ms` | Ephemeral HMAC REST creds + TLS 1.3 |
| **4** | **Authorized PSTN Breakout (Gated Phase B)** | Carrier tariff | IP unreachable / sustained failure + allowlist + atomic budget | Carrier voice grade | Licensed UL-VNO + eKYC + valid CLI + IP CDR |

### Explainable Scoring & Hysteresis (Anti-Thrashing)
- **Inputs per candidate path:** `reachable (bool)`, `ewma_rtt_ms`, `ewma_loss_pct`, `ewma_jitter_ms`, `marginal_cost_inr`, `security_ok (bool)`, `battery_penalty`, `destination_compat (bool)`.
- **Filter first (hard gates):** Drop any path failing `reachable`, `security_ok`, `destination_compat`, or budget/regulatory policy.
- **Score survivors:** Deterministic weighted rank favoring zero-carrier-cost & lowest RTT/loss; tie-break by lowest battery penalty.
- **Hysteresis rules:**
  - *Switch-down (degradation):* Require **3 consecutive 1 s samples** exceeding `loss > 5%` OR `jitter > 50 ms` OR `RTT > 350 ms` (or immediate `onLost` / RTP silence `≥ 2.5 s`).
  - *Switch-up (recovery to cheaper path):* Require **15 s stability** on the better path before migrating back (prevents Wi-Fi-edge ping-pong).
- **Audit record:** Every transition logs `{call_session_id, from_path, to_path, trigger_metric, score_snapshot, transition_ms, outcome}`.

---

## 2. Network Quality Monitor & Recovery FSM (H5)

```mermaid
stateDiagram-v2
    [*] --> Healthy
    Healthy --> Degraded: "3s EWMA loss>5% or RTT>350ms"
    Healthy --> HardDrop: "onLost / WSS close / RTP silence>=2.5s"
    Degraded --> Healthy: "5s clean stats"
    Degraded --> IceRestart: "Alternate interface available"
    HardDrop --> IceRestart: "New IP / backup Network up"
    HardDrop --> AriRescue: "No IP path for >=3s & fallback authorized"
    IceRestart --> Healthy: "ICE connected + RTP advancing"
    IceRestart --> TurnTlsFallback: "UDP ICE failed after 3s"
    TurnTlsFallback --> Healthy: "turns:443 connected"
    TurnTlsFallback --> AriRescue: "All IP paths failed"
    AriRescue --> Rescued: "legC bridged (4-8s hold gap)"
    AriRescue --> Terminated: "legC failed/timeout"
```

- **Local vs. Server Responsibilities:**
  - *Client-local:* `ConnectivityManager.NetworkCallback`, `RTCStats` polling (1 Hz during active call), Opus FEC/DTX, `restartIce()`, TURN-443 retry, Ed25519 LAN fallback.
  - *Server-side:* RTP/RTCP inactivity monitor (`GET /ari/channels/{id}/rtp_stats`), ARI Stasis bridge hold/swap, split-leg CDR/CEL accounting, FCM wake-up for offline callees.

---

## 3. Quantitative Handover Taxonomy (No Misleading Labels)

| Term | Measured / Expected Audio Gap | Honest User Perception | Allowed Marketing / Engineering Claim |
| --- | --- | --- | --- |
| **Seamless handover** | **`<300 ms`** | Unnoticeable or tiny syllable clip | **Reserved strictly for carrier eSRVCC / verified make-before-break `IP→IP` under 300 ms** |
| **Fast active-call recovery** | **`300 ms – 3,000 ms`** | Brief mute/glitch, call clearly stays up | *"Automatic call recovery"* (ICE restart / `NetworkCallback` `IP→IP`) |
| **Zero-drop call rescue** | **`4,000 ms – 10,000+ ms`** | Audible hold/comfort chime while backup leg rings | *"Zero-drop backup-line rescue"* — **NEVER call a 4–8 s B2BUA swap "seamless handover"** |
| **Re-establishment** | Call ends, user/app redials | Disconnected & called back | *"Auto-redial"* |

---

## 4. Five-Way Active-Call Continuity Comparison (H2)

| Approach | How It Works | Typical Gap | Codec / DTMF Risk | Complexity | When to Use |
| --- | --- | --- | --- | --- | --- |
| **1. Break-before-make (`restartIce`)** | Old path dies → re-gather on new IP → SDP update | `1–10 s` *(measured `10.2 s` Chrome DHCP)* | Low (same dialog/bridge) | Low | Baseline browser & single-radio Android |
| **2. Make-before-break (`IP→IP`)** | Android `requestNetwork()` keeps Wi-Fi + cellular alive → pre-gather ICE on backup `netId` → nominate new pair | `0.2–1.5 s` *(unproven yet; target for `EXP-2`)* | Low | High (Android `NetworkMonitor` + trickle ICE) | **Best target for native Android roaming** |
| **3. Dual-media overlap** | Transmit RTP simultaneously on two paths (multipath/FEC duplication) | `0 ms` (if 1 survives) | Needs custom server mixer/dedup | Very High (2× bw & battery) | Defer (not justified for general app) |
| **4. Server-controlled ARI bridge rescue** | `legA` stays `Up` in Asterisk mixing bridge; dead `legB` removed; comfort tone plays; `legC` originated & bridged | **Control plane: `6.4 ms` ([EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt))**; **Real PSTN total: ~5–10 s** *(detect + ring)* | **Med** (Asterisk transcodes Opus↔G.711 if needed; RTP clock reset/brief clip possible) | Medium–High | **Authorized `IP→PSTN` permanent Wi-Fi loss rescue** |
| **5. Session re-establishment** | Hang up and place new call | `8–20 s` + user friction | None | Trivial | Fallback if B2BUA anchor lost |

### Gate 2 `EXP-3` Evidence ([EV-08](evidence/EV-08_exp3_ari_bridge_swap.txt)) — Asterisk 22.12.0 ARI Mechanics
- Tested on an isolated ephemeral `andrius/asterisk:22.12.0_debian-trixie` container (`127.0.0.1:18088`).
- `legA` and `legB` entered mixing bridge `f8836f3d-0a86-4b74-a734-f3d80ed42b92`.
- After `DELETE /ari/channels/exp3-legB` (simulating permanent IP failure):
  - **`legB_kill → hold_tone` (`tone:ring` playback started):** **`2.9 ms`**
  - **`legB_kill → legC_stasis` (`StasisStart`):** **`4.1 ms`**
  - **`legB_kill → legC_bridged` (`addChannel` complete):** **`6.4 ms`**
  - **`legA_state = Up`**, **`legA_destroyed = False`**, **`final_bridge_channels = ['exp3-legA', 'exp3-legC']`**, **`0 active channels`** after teardown.
- **Required Production Accounting (CDR Split Warning):** Standard Asterisk CDRs **split `legA`, `legB`, and `legC`**. Production continuity must attach a shared master `call_session_id` channel variable to every leg and consume **Asterisk CEL (`LINKED`, `BRIDGE_ENTER`, `BRIDGE_EXIT`)** so billing accurately separates `ip_billsec` (₹0) from `carrier_billsec` (paid).
- **Alternative Comparison Note:** An SFU/room engine (**Option C: LiveKit + SIP Bridge**) expresses rescue identically (`removeParticipant(dead)` + `createSipParticipant(fallback)` into the same room) with less custom dialplan state — to be benchmarked in Gate 3.
