# Mid-Call Continuity Architecture Specification (IP → Cellular B2BUA Handoff)

**Scope:** Design specification for handing off an **already-connected** Wi-Fi/WebRTC IP call to a cellular/PSTN fallback leg when the device permanently loses IP connectivity mid-conversation (extending Phase 6's *pre-answer* IP-to-SIM failover).

**Constraints:** Compatible with the Call_Helper ₹0 local Asterisk 22 B2BUA lab (no cloud-hosted PBX required); production PSTN termination notes included for India UL-VNO / DoT compliance.

---

## 1. Problem Statement: Pre-Answer Failover vs. Mid-Call Continuity

| Scenario | State when Wi-Fi fails | Mechanism | Interruption |
| --- | --- | --- | --- |
| **Phase 5B (`restartIce()`)** | Call `ESTABLISHED`, transient Wi-Fi drop (< 10–15 s) or DHCP IP change | SIP `re-INVITE` + `RTCPeerConnection.restartIce()` | ~1–10 s audio pause; stays ₹0 IP |
| **Phase 6 (Pre-Answer Failover)** | Call `IDLE` or `RINGING`, callee offline or unanswered within 6 s | Asterisk dialplan cascade to `ROUTE_FAILOVER_CARRIER` | < 100 ms (offline) or 6 s ring timeout |
| **Mid-Call Continuity (this spec)** | Call `ESTABLISHED`, callee's Wi-Fi drops **permanently** (e.g., walks out of router range into elevator / SIM-only area) | Asterisk B2BUA anchor keeps Caller leg alive, plays comfort/hold tone, originates PSTN fallback leg, swaps bridge via `ChannelRedirect` / `Bridge` | ~3–6 s soft hold with comfort chime; **zero hangup** |

---

## 2. Why a B2BUA Anchor Is Mandatory

In direct P2P WebRTC or pure SIP proxy mode (`direct_media=yes`), neither signaling proxy nor peers can splice a cellular PSTN call into a dying UDP DTLS-SRTP tuple without terminating the dialog.

Because Call_Helper already anchors every call through **Asterisk 22 (`direct_media=no`)**, Caller (`PJSIP/1001-legA`) and Callee (`PJSIP/1002-legB`) sit in a **Mixing Bridge** managed by Asterisk. That lets Asterisk:
1. Keep `legA` **100% established** with valid DTLS-SRTP keys while `legB` dies.
2. Inject hold Music-on-Hold / gentle periodic comfort tone into `legA` so the caller knows handoff is in progress (not dead air).
3. Originate a brand-new `legC` (`PJSIP/+919999000002@kamailio-trunk-opus`) to the callee's `fallback_pstn_number`.
4. Atomically swap `legA` into a bridge with `legC` (dropping the dead `legB`) using `Bridge()` / `ChannelRedirect` / AMI `Redirect` / ARI `POST /bridges/{id}/addChannel`.

---

## 3. Sequence Diagram

```mermaid
sequenceDiagram
    participant A as Caller (1001 / WebRTC)
    participant AST as Asterisk 22 B2BUA (Bridge)
    participant B_IP as Callee (1002 / Wi-Fi IP)
    participant API as Control API + Postgres
    participant CAR as Carrier Trunk / Mock Carrier

    Note over A,B_IP: Phase 1 — Active ₹0 IP Call (Bridge #1: legA <-> legB)
    A->>AST: DTLS-SRTP Opus
    AST->>B_IP: DTLS-SRTP Opus

    Note over B_IP: Callee permanently loses Wi-Fi
    B_IP--xAST: RTP silence (rtp_timeout=8s) / ICE disconnect

    Note over A,AST: Phase 2 — Detect & Grace Period (Do NOT drop legA!)
    AST->>AST: Monitor RTP timeout / ARI ChannelVar / RTCP loss
    AST->>A: Play comfort tone / "Switching to mobile..."
    Note over B_IP,AST: Grace window (4s) allows restartIce() to succeed first

    alt restartIce() succeeds within 4s
        B_IP->>AST: re-INVITE (new Wi-Fi/4G IP)
        AST->>A: Resume IP Bridge #1 (₹0.00/min)
    else Still unreachable after 4s grace
        Note over AST,CAR: Phase 3 — Originate Cellular Fallback Leg
        AST->>API: POST /api/v1/cdrs/failover (MIDCALL_RTP_TIMEOUT)
        API-->>AST: fallback_pstn_number (+919999000002)
        AST->>CAR: INVITE sip:+919999000002@kamailio-trunk (PAI=caller CLI)
        CAR-->>AST: 200 OK (Callee answers cellular/mock-carrier legC)

        Note over A,CAR: Phase 4 — Atomic Bridge Swap (ChannelRedirect / ARI)
        AST->>AST: Remove dead legB from Bridge #1 & hangup legB
        AST->>AST: Stop comfort tone on legA
        AST->>AST: Bridge(legA, legC) — seamless audio resume!
        A->>AST: Continuous DTLS-SRTP Opus (same Call-ID!)
        AST->>CAR: Transcoded/Pass-through Opus/G.711 RTP
        Note over A,CAR: CDR finalized: attempted=ROUTE_FREE_IP, final=ROUTE_FAILOVER_CARRIER, split billsec
    end
```

---

## 4. Concrete Asterisk 22 Implementation Blueprint

### 4.1 RTP Dead-Peer Detection (`pjsip.conf` + `rtp.conf`)
Keep `rtp_timeout` tight **only** on mobile IP endpoints (`1002`), never shorter than the `restartIce()` grace period:
```ini
[webrtc-endpoint](!)
rtp_timeout = 12        ; 12s zero inbound RTP = declare legB dead
rtp_timeout_hold = 60   ; Don't drop a deliberately held call
```

### 4.2 Bridge Continuity Orchestrator (ARI Stasis App or AMI Daemon)
In production, prefer a lightweight Python **ARI Stasis worker** (no dialplan race conditions) connected to `ws://172.28.0.30:8088/ari/events`:

1. **Enter Stasis on answered hybrid calls** (instead of implicit `Dial()` bridge):
   - Create mixing bridge `br-{call_id}` and add both `legA` and `legB`.
2. **Detect permanent drop** when ANY of these fires for `legB`:
   - `ChannelDestroyed` / `StasisEnd` with cause != `Normal Clearing (16)` (abnormal TCP/WSS drop without caller BYE), OR
   - Custom RTCP/RTP silence monitor via `GET /ari/channels/{legB}/rtp_stats` showing `rxcount` stalled for `>= 6 s` AND `DEVICE_STATE(PJSIP/1002) == UNAVAILABLE`.
   - **Critical guard:** If `legA` sent `BYE` (normal caller hangup), tear down the bridge immediately — never trigger handoff.
3. **Play comfort hold tone on `legA`** (`POST /ari/bridges/{br}/play?media=sound:beep` or looping MoH class `handoff-hold`).
4. **Wait 4 s `restartIce()` grace window:** if `legB` recovers RTP, cancel playback and resume ₹0 IP immediately.
5. **Originate `legC` to `fallback_pstn_number`** (`POST /ari/channels`):
   - `endpoint`: `PJSIP/+919999000002@kamailio-trunk-opus`
   - `callerId`: caller's selected virtual CLI (`+918000001001`)
   - `variables`: `{ "X_ROUTE_PATH": "midcall-failover-carrier", "X_HANDOFF_PARENT": "{call_id}" }`
6. **Atomic swap on `legC` `ChannelStateChange -> Up`:**
   - `DELETE /ari/playbacks/{pb}` (stop comfort tone)
   - `POST /ari/bridges/{br}/addChannel?channel={legC}`
   - `DELETE /ari/channels/{legB}` (reap zombie IP leg)
   - `POST /api/v1/cdrs/failover` with `reason=MIDCALL_RTP_TIMEOUT` and measured `failover_ms`!

### 4.3 Pure-Dialplan Fallback (`ChannelRedirect` + `G()` option)
If avoiding an external Stasis daemon in a minimal lab, Asterisk's `Dial(..., gF(context^exten^prio))` flags or AMI `Redirect` can move `legA` into a `[midcall-handoff]` context:
```ini
[midcall-handoff]
exten => s,1,Playback(beep)
 same => n,Set(FB_RESP=${CURL(${CONTROL_API}/api/v1/cdrs/failover,...)})
 same => n,Dial(PJSIP/${FALLBACK_NUM}@kamailio-trunk-opus,30,m(default)b(sub-add-route-hdr^s^1(midcall-failover,${RESOLVED_CLI})))
 same => n,Hangup()
```
Using `m(default)` plays hold music/tone to `legA` while `legC` rings, keeping `legA`'s SIP dialog alive continuously.

---

## 5. Split-Billing & CDR Accounting
To keep unit economics exact for hybrid free-IP + paid-PSTN calls:
- Track `ip_billsec` (seconds in Bridge #1 before `handoff_at`, billed at `₹0.0000/min`).
- Track `carrier_billsec` (seconds after `legC` answered until hangup, billed at `mock_carrier_rate_per_min_inr`).
- Store `handoff_reason` (`MIDCALL_RTP_TIMEOUT`, `MIDCALL_WSS_DROP`, `MIDCALL_ICE_FAILED`) and `handoff_gap_ms` (comfort-tone duration between drop detection and `legC` media active).

---

## 6. Edge Cases & Security / Regulatory Notes
1. **Prevent double-billing / ghost ring:** Only fire `legC` when `legA` is still `Up` and `legB` has not re-established RTP within the 4 s grace window.
2. **Simultaneous ring vs. sequential handoff:** Avoid ringing `legC` proactively while `legB` is healthy (wastes carrier setup signaling and confuses the user with a second call-waiting beep).
3. **Caller ID spoofing prevention:** Preserve only verified caller CLIs assigned to the subscriber in `virtual_numbers` (`P-Asserted-Identity` signed by the control plane).
4. **India TRAI / DoT Compliance Note:** In production India deployments, bridging an internet VoIP leg (`legA`) to a domestic PSTN/mobile leg (`legC`) constitutes **IP-PSTN interconnect / toll-bypass territory** unless terminated exclusively through a licensed **UL-VNO / Access Service Provider** compliant with DoT interconnection, lawful interception (LI), and CLI preservation rules. Keep Phase 6 & mid-call handoff tests strictly confined to the local ₹0 `asterisk-mock-carrier` lab.
