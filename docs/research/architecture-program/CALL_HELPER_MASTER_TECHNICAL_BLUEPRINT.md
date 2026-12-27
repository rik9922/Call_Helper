# Document 09 — Call_Helper Master Technical Blueprint

- **Document ID:** `DOC-09` (`CALL_HELPER_MASTER_TECHNICAL_BLUEPRINT.md`)
- **Stage:** Stage 3 / Gate 3 — Target 6-Layer System Blueprint (Option B)
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

---

## 1. Six-Layer Target Architecture

```mermaid
flowchart TB
    subgraph L1["Layer 1: Client Layer"]
        AND["Native Android (Kotlin + Compose + Core-Telecom + Tink Ed25519)"]
        WEB["Web Dialer + Guest /c/token (Next.js 16 + HttpOnly Cookies)"]
    end
    subgraph L2["Layer 2: Connectivity Intelligence Layer"]
        CM["NetworkCallback + EWMA Telemetry + Path-Selection FSM (Hysteresis)"]
        NSD["Android NsdManager (mDNS/DNS-SD) + Signed LAN Handshake"]
    end
    subgraph L3["Layer 3: Communication & Media Layer"]
        LAN["Tier 1A: Direct P2P WebRTC (iceServers=[], Ed25519-Bound DTLS E2EE)"]
        EDGE["Edge Gateway (Caddy/TLS + JSON/WSS Signaling + Kamailio SIP Edge)"]
        TURN["Coturn 4.19 (turns:443/tcp + UDP, SSRF Denied, HMAC Creds)"]
    end
    subgraph L4["Layer 4: Call Lifecycle Orchestration"]
        ORCH["ARI Stasis Orchestrator (Session State, Bridge Swap, Hold Tone, CEL)"]
    end
    subgraph L5["Layer 5: Control Plane"]
        API["FastAPI Control API (Non-Root, 3 Trust Tiers, Device Refresh)"]
        REDIS["Redis 7 (Distributed Sliding-Window RL + Active Call State)"]
    end
    subgraph L6["Layer 6: Infrastructure & External"]
        AST["Asterisk 22.12.0 (B2BUA Anchor, Opus FEC, rtp_timeout=30)"]
        PG["PostgreSQL 16 (Alembic, Advisory-Lock Budget, CDR/CEL + Public IP)"]
        FCM["Firebase Spark FCM HTTP v1 (Optional, Data-Only HIGH)"]
        VNO["Tier 3: Licensed UL-VNO SIP Trunk (Phase B Legal-Gated Only)"]
    end

    AND --> CM --> NSD --> LAN
    AND & WEB --> EDGE
    EDGE --> API
    EDGE --> ORCH
    AND & WEB -.-> TURN
    API --> REDIS & PG
    API -.-> FCM
    ORCH --> AST --> PG
    AST -->|"SIP Trunk (RFC 8760 SHA-256)"| VNO
```

---

## 2. Component Responsibility & Failure-Mode Contract

| Component | Single Clear Responsibility | Failure Mode & Degraded Behavior |
| --- | --- | --- |
| **Android Client** | Native UI, `core-telecom` (in+out), HW audio, Tink Ed25519 keys, `NetworkCallback`, local `NsdManager` | Offline/WAN dead → switches automatically to Tier 1A LAN; FCM delayed → shows missed-call retry |
| **Web / Guest Client** | Browser UI, 1-tap `/c/<token>`, `HttpOnly` auth, WebRTC media | No serverless LAN discovery (points to local LAN node if deployed); WebView mic blocked → prompt "Open in Chrome" |
| **Path-Selection FSM** | Deterministic ranking (`LAN → Direct IP → TURN → Authorized PSTN`) + 3 s/15 s hysteresis | Telemetry missing → conservative fallback to Direct IP / TURN |
| **JSON/WSS Signaling Edge** | Authenticated client WebSocket sessions, SDP/ICE/restart relay, rate limiting | Client disconnect → 30 s grace window preserving ARI `legA` while client reconnects |
| **Kamailio 6.1.6** | Optional SIP edge for desk phones/Linphone + carrier trunk dispatch (`pike` + `EDGE_HARDEN`) | Down → direct JSON/WSS calls unaffected if separate; trunk calls fail cleanly with `503` |
| **Asterisk 22 ARI Core** | Media anchoring (`direct_media=no`), Opus↔G.711 transcoding, ARI mixing bridge, DTMF, `L()` cutoff | Restart → clients auto-reconnect WSS; stale `ROUTED` CDRs reaped on startup |
| **Coturn 4.19** | Symmetric NAT / UDP-blocked relay (`udp:3478` + `turns:443/tcp`) + SSRF rules | Down → same-LAN & direct srflx IP calls continue; strict-NAT calls report `ICE_RELAY_UNAVAILABLE` |
| **Control API** | Identity, 5-layer device auth, scoped DID pools, ENUM, atomic PSTN reservations, guest tokens | Restart → active Asterisk media continues uninterrupted; startup reaper reconciles stale `ROUTED` rows |
| **Redis 7** | Distributed sliding-window rate limits + nonce replay cache | Down → fail-closed for PSTN/guest writes, fail-degraded to strict low per-worker limit for auth |
| **PostgreSQL 16** | Source of truth (Alembic-managed), advisory-lock budget reservations, immutable CDR + CEL | Down → no new PSTN/auth; existing active LAN & bridged media survive until hangup |

---

## 3. Unified Signaling & Hardened REST API Contracts

### 3.1 Client JSON/WSS Envelope (Online & Offline LAN Unified)
Every online message rides TLS 1.3 WSS (`Authorization: Bearer <short_jwt>`). Every **offline LAN** message rides the **exact same payload** wrapped in an **Ed25519 signature** (`EXP-1` format):

```json
{
  "type": "call_offer | call_answer | ice_candidate | ice_restart | hangup | telemetry | ping",
  "version": 1,
  "call_session_id": "cs_<uuid>",
  "from_peer_id": "<sha256_pubkey_16>",
  "to_peer_id": "<target_account_or_pubkey_16>",
  "nonce": "<16B_base64url>",
  "ts": 1798352000,
  "payload": {
    "sdp": "v=0...",
    "dtls_fingerprint": "SHA-256:AA:BB:...",
    "path_tier": "lan_p2p | direct_ip | turn_relay"
  },
  "ed25519_pubkey_b64": "<required_for_offline_lan>",
  "signature_b64": "<required_for_offline_lan>"
}
```

### 3.2 Hardened REST API Deltas vs. `561148a`
- **`GET /api/v1/numbers/pool` (Fixes `DEF-01`):** User JWT returns `{summary: {available, mine}, my_numbers: [...]}` — zero cross-account `account_code` or `last_used_at` exposure. Admin/internal token returns full inventory.
- **`POST /api/v1/enum` (Fixes `DEF-02`):** Strictly internal/admin; remove write form from standard `NetworkLabView.tsx`.
- **`POST /api/v1/auth/refresh` (Fixes `DEF-21`):** Exchanges rotating device-bound refresh credential (or signed Ed25519 device nonce) for a new short-TTL access JWT (15 min) so Deep-Doze FCM wake-ups never fail silently.
- **`POST /api/v1/devices` & `DELETE /api/v1/devices/{id}`:** First-class revocable per-device Ed25519 key registry (replaces random `and-<uuid>` strings).
- **`POST /api/v1/route/resolve` (Fixes `DEF-03`):** Uses `pg_advisory_xact_lock` + in-flight `ROUTED` reservations (`EV-11` pattern).

---

## 4. Target Data Architecture (Alembic Migrations)

- **New Tables:**
  - `devices` (`id`, `subscriber_id`, `ed25519_pubkey_b64`, `device_label`, `platform`, `revoked_at`, `created_at`)
  - `refresh_tokens` (`id`, `device_id`, `token_hash`, `expires_at`, `rotated_from`, `revoked_at`)
  - `call_sessions` (`call_session_id` PK, `caller_account`, `callee_account`, `orig_public_ip`, `term_public_ip`, `lat_lon_opt`, `started_at`, `ended_at`)
  - `call_legs` (`leg_id` PK, `call_session_id` FK, `leg_type` [`lan_p2p|ip_webrtc|guest_web|pstn_fallback`], `channel_id`, `route_decision`, `reserved_seconds`, `billsec`, `cost_inr`, `disposition`)
  - `path_transition_events` (`id`, `call_session_id`, `from_path`, `to_path`, `trigger_metric`, `transition_ms`, `outcome`, `created_at`)
- **CDR Fix (`DEF-18`):** Captures `orig_public_ip` / `term_public_ip` (required before any DoT Internet Telephony trial) and links every split ARI leg via `call_session_id` + Asterisk CEL.

---

## 5. Production Network & Deployment Topology

```mermaid
flowchart LR
    INET["Internet / Mobile / Facility Users"] -->|"HTTPS/WSS :443"| CADDY["Caddy / Reverse Proxy (Public WebPKI TLS 1.3)"]
    INET -->|"turns:443/tcp & turn:3478/udp"| TURN["Coturn 4.19 (SSRF Denied + Quotas)"]
    CADDY --> API["control-api (2+ Uvicorn Workers, Non-Root)"]
    CADDY --> GW["JSON/WSS Signaling Gateway"]
    GW --> AST["Asterisk 22 (Private Net Only — NO Direct :8089!)"]
    EDGE["Kamailio 6.1 (:5061 TLS, fail2ban/pike native IP)"] --> AST
    API --> REDIS["Redis 7"] & PG["PostgreSQL 16 (WORM Backup >=1yr for Tier 3)"]
```

- **Key Production Security Differences vs. Local Mac Lab:**
  1. Native Linux VPS eliminates OrbStack's `172.28.0.1` NAT collapse → true per-client L3/L4 `pike`/`fail2ban` IP banning works properly.
  2. Asterisk `:8089` is **never published publicly** (`DEF-17` closed).
  3. Public WebPKI (Let's Encrypt / ZeroSSL) replaces local `mkcert`; KMS/Vault replaces flat `.env`.
  4. `turns:` runs on **TCP `:443`** so restrictive corporate firewalls pass TLS relay traffic cleanly.
