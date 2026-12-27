# Document 07 — Security & Indian Telecom Regulatory Assessment

- **Document ID:** `DOC-07` (`SECURITY_AND_REGULATORY_ASSESSMENT.md`)
- **Stage:** Stage 2 / Gate 2 — STRIDE Threat Model, Encryption Boundaries & Regulatory Analysis
- **Baseline Commit:** `561148a` (`main`) | **Date:** 2026-12-27

> **Legal Disclaimer:** This is engineering regulatory research grounded in primary Indian notifications — **not legal advice**. Formal Indian telecom counsel sign-off is mandatory before any external PSTN call, sandbox filing, or commercial launch.

---

## 1. STRIDE Threat Model Across All Tiers

| Threat | Tier / Surface | Existing Control (`561148a`) | Open Gap (Ref) | Severity | Required Mitigation |
| --- | --- | --- | --- | --- | --- |
| **Spoofing** | Offline LAN signaling & beacons | None! | Unsigned multicast & spoofable `POST /signal/offer` (`DEF-12`, [EV-05](evidence/EV-05_defect_repro_offline_lan.txt)) | **High** | Ed25519 signature over `{call_id, peer_id, pubkey, dtls_fp, nonce, ts}` + QR/TOFU/SAS (`EXP-1` proven!) |
| **Spoofing** | Outbound Caller ID (`X-Caller-ID`) | `numbering.py` enforces ownership | None on owned DIDs | Mitigated | Maintain ownership enforcement & no CLIR |
| **Tampering** | Offline LAN SDP DTLS fingerprint | None (`ssl=False`) | MITM can swap DTLS cert (`DEF-11`, `DEF-12`) | **High** | Verify signed fingerprint before `setRemoteDescription()` (`EV-07`: `403 DTLS_FINGERPRINT_MISMATCH`) |
| **Tampering** | Client-supplied `X-Forwarded-For` / `X-Internal-Token` | `proxy.ts` + `hmac.compare_digest` | `proxy.ts` strips XFF globally (`DEF-19`) | **Medium** | Production reverse-proxy right-most untrusted hop parsing |
| **Repudiation** | Call billing, PSTN blocks, admin changes | `call_detail_records` logs blocks/failovers | Missing **Public IP** (`DEF-18`), no CEL split-leg log, restart can stick `ROUTED` | **Medium** | Add `orig_public_ip`/`term_public_ip`, CEL ingestion, startup stale-`ROUTED` reaper |
| **Info Disclosure** | Multi-number pool API | User JWT required | `GET /numbers/pool` returns **all users'** accounts/DIDs/timestamps (`DEF-01`, [EV-02](evidence/EV-02_defect_repro_pool_and_enum.txt)) | **High** | Scope strictly to caller's rows + aggregate available count |
| **Info Disclosure** | Web credential storage | `AndroidKeyStore` on Android | Web stores JWT & Ed25519 privkey in `localStorage` (`DEF-20`) | **Medium** | `HttpOnly; Secure; SameSite=Strict` cookies + non-extractable WebCrypto |
| **Denial of Service** | Direct Asterisk `:8089` WSS flood | Kamailio `pike` on `:5060/:5061` | **`:8089` bypasses Kamailio!** (`DEF-17`); in-memory RL fails >1 worker (`DEF-04`) | **High** | Kamailio + `rtpengine` (or Option B edge) fronting `:8089`; Redis rate limiters; `fail2ban` on `security.log` |
| **Elevation / Fraud** | Concurrent PSTN budget overspend | Dual allowlist + `L()` cutoff | Non-atomic sum allowed `5/5` calls (`DEF-03`, [EV-03](evidence/EV-03_defect_repro_pstn_race_and_ratelimit.txt)) | **High** | `pg_advisory_xact_lock` + `ROUTED` reservations (`EV-11` proven `1/20`!) |
| **Elevation / Fraud** | Guest link abuse | 128-bit token, 10m TTL, `[from-guest]` lock | Hangup hook miss leaves `guest_*` until TTL sweep | Low–Med | Add periodic background expired-guest reaper |

---

## 2. Five-Layer Identity, Key Custody & Encryption Boundaries

| Layer | Purpose | Current State (`561148a`) | Target State (Post-Gate 3) |
| --- | --- | --- | --- |
| **1. User Authentication** | Prove who owns the account | Password or Ed25519 challenge (`invite_only`, uniform `200`) | Add short-TTL JWT + rotating device-bound refresh credential (`DEF-21`) |
| **2. Device Identity** | Uniquely identify each handset | Unattested random `and-<uuid>` | Per-device Ed25519 keypair registered to account (revocable individually) |
| **3. Key Custody** | Protect private keys at rest | Android: `AndroidKeyStore` AES-256-GCM (**API 33+ crash risk `DEF-08`**); Web: `localStorage` (`DEF-20`) | Android: Tink/Lazysodium Ed25519 wrapped in `AndroidKeyStore` (API 26–36); Web: non-extractable WebCrypto / `HttpOnly` cookie |
| **4. Account Recovery** | Recover SIM-less account on lost phone | **UNDEFINED** | Encrypted recovery phrase / paper QR / multi-device cross-sign |
| **5. Peer Verification** | Know who you are actually calling | Online DB lookup; **NONE offline (`DEF-12`)** | Signed DTLS fingerprint bound to Ed25519 pubkey + QR/directory/TOFU+SAS (`EXP-1`) |

### Encryption Boundary Truth Table
- **TLS 1.3 / WSS:** Protects signaling & REST payloads in transit. *(Broken in `lan_peer.py:849` `ssl=False`.)*
- **DTLS-SRTP:** Protects RTP media **per peer-connection leg**.
- **Hop-by-Hop Media Encryption (Current Tier 2/3):** `User A ⇄ Asterisk ⇄ User B` — Asterisk decrypts media to bridge/transcode/record/anchor. **NOT E2EE.**
- **Genuine End-to-End Encryption (E2EE):** Only achievable on direct P2P calls with verified DTLS fingerprints (Tier 1 post-`EXP-1`) or SFU SFrame (**RFC 9605**). **Fundamentally incompatible with PSTN termination.**

---

## 3. Indian Telecom Regulatory Analysis (5 Distinct Legal Categories)

| Category | Legal / Regulatory Regime (India) | Applies to Call_Helper? | Key Requirements & Restrictions |
| --- | --- | --- | --- |
| **1. Private / Closed App-to-App IP Comms** | OTT IP communication (no PSTN/E.164 breakout); IT Act / DPDP Act 2023 | **YES — Tier 1 (Offline LAN) & Tier 2 (pure IP/guest links)** | No telecom license historically required for pure OTT app-to-app, **subject to** Telecommunications Act 2023 notification monitoring, DPDP Act 2023 consent/privacy, and no E.164 PSTN interconnect. |
| **2. Internet Telephony** | DoT Unified License (UL) / UL-VNO Access/Internet Service Authorization | **YES — if offering public SIP/VoIP service w/ Indian numbering** | Mobile numbering series mandated; **NO CLIR**; **mandatory Public IP (and lat/long where feasible) in CDRs** (`DEF-18`); clear `112` limitation notice ([DoT/SARAS](https://www.saras.gov.in/)). |
| **3. PSTN / PLMN Termination** | Licensed TSP / UL-VNO PoI; TRAI IUC & CLI rules | **YES — Tier 3 (`real-pstn-trunk`)** | Zero illegal toll bypass / zero SIM boxes; strictly via authorized interconnect; TRAI **IUC (17th Amendment)** cuts NLD carriage ceiling **₹0.35 → ₹0.06/min eff. Jan 1, 2027** ([PIB](https://www.pib.gov.in/)). |
| **4. Telecom Service Resale** | DoT UL-VNO guidelines (VNO = extension of NSO) | **YES — if reselling partner minutes/DIDs** | Requires formal UL-VNO authorization + NSO agreement + matching LI/CDR/eKYC obligations ([DoT](https://dot.gov.in/)). |
| **5. Public Communications Network Operation** | Telecommunications Act, 2023 (authorisation regime) | **NO** *(unless running own tower/public access infra)* | Do not operate unauthorized public telecom networks. |

### Regulatory Sandbox Reality (`G.S.R. 905(E)`, Notified October 21, 2026)
- **Source:** Ministry of Communications / DoT, *Telecommunications (Regulatory Sandbox) Rules, 2026* (**`G.S.R. 905(E)`**, Oct 21, 2026; prior draft `G.S.R. 736(E)`, Nov 27, 2024).
- **Fee & Duration:** **₹10,000 non-refundable** portal processing fee; **up to 24 months** initial validity (+12 mo extensions requested ≥30 days prior).
- **Exemptions:** Case-by-case only (never automatic); TRAI consulted when TRAI Act provisions are involved.
- **Commercial Ban During Sandbox (Critical Correction):** Sandbox services **cannot be commercially sold or made generally available**, and test users participate voluntarily with prior consent and **cannot be charged fees**. **Therefore, B2B cross-subsidy revenue cannot fund an active sandbox trial** — commercial launch requires separate authorization after sandbox evaluation.

### DPDP Act 2023 & Data Governance Checklist
- Explicit plain-language consent covering account metadata, push token (`FCM`), and CDR retention (separate purpose from PSTN eKYC).
- Clear revocation/erasure workflow (delete push tokens, rotate/purge inactive accounts) vs. statutory ≥1-year CDR retention for any authorized Tier 3 service.
- Mandatory in-app **emergency `112` disclaimer** + OS native dialer handoff whenever a cellular radio exists.

---

## 4. Open Questions for Qualified Indian Telecom Counsel (Before Any Tier 3 Work)

1. Does a **private facility/campus offline-LAN + closed-group IP app** (zero E.164 PSTN breakout, no public interconnect) trigger any authorization requirement under the *Telecommunications Act, 2023* authorization rules?
2. Can Call_Helper operate purely as a **technology vendor** supplying software to a licensed UL-VNO/Access Licensee (so the licensee holds the CAF/eKYC, DIDs, LI, and PSTN tariff relationship)?
3. Under **`G.S.R. 905(E)`**, can an entity trial **dynamic virtual DID pooling (10:1–25:1)** and **Ed25519 SIM-less auth paired with DigiLocker eKYC** strictly for free consenting testers?
4. What exact **CDR schema fields** (orig/term Public IP, port, NAT mapping, lat/long, NTP sync) and **WORM retention duration** satisfy DoT/UL-VNO audit requirements?
5. What **DPDP Act 2023** consent & data-localization requirements apply to optional **Google FCM HTTP v1** push wake-up tokens?
6. Is **pre-answer or mid-call failover** from an OTT IP leg to a licensed domestic SIM leg permitted through a single NSO/UL-VNO PoI without triggering toll-bypass restrictions?
