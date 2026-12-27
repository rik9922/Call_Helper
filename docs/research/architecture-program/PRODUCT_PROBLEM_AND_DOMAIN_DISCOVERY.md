# Document 01 — Product Problem Validation & Domain Discovery

- **Document ID:** `DOC-01` (`PRODUCT_PROBLEM_AND_DOMAIN_DISCOVERY.md`)
- **Stage:** Stage 1 — Product Problem Validation & Repository Audit
- **Baseline Commit:** `561148a` (`main`, tag `v1.0.0-sandbox-candidate`)
- **Date:** 2026-12-27
- **Evidence Standard:** Every material claim is graded `E0`–`E4` per the Stage 1 Evidence Ladder. **Zero primary user interviews have been conducted to date**; all demand, willingness-to-pay, and adoption claims are explicitly marked `E0` until validated with real users.

---

## 0. Evidence Ladder & Critical Revalidation of the First-Assignment Report

| Grade | Definition |
| --- | --- |
| **E0** | Unverified assumption, hypothesis, or market speculation (no primary data). |
| **E1** | Supported by source-code inspection or static configuration analysis. |
| **E2** | Reproduced with a deterministic automated test or isolated script. |
| **E3** | Verified through a real physical-device or real-network experiment. |
| **E4** | Supported by independent external research, primary standards, official Gazette/regulatory documents, or field user research. |

### Re-Examination of the 10 First-Assignment Claims

| # | Topic | Prior Report Framing | Evidence Grade(s) | Separate Lenses: Global / India / Lab / User Feedback / Assumptions | Corrections Required |
| --- | --- | --- | --- | --- | --- |
| **1** | **Indoor cellular dead zones** | "Verified P0 real-world problem" | **E4** (propagation physics & carrier reports) / **E0** (Call_Helper demand) | **Global/India:** Reinforced concrete, low-E glass, basements, and high-frequency 4G/5G bands degrade indoor RF penetration; TRAI Drive Tests and Opensignal/GSMA analyses confirm operators rely on VoWiFi and IBS ([GSMA VoWiFi](https://www.gsma.com/), [Opensignal](https://www.opensignal.com/)). **Lab:** POCO F4 5G holds Wi-Fi calls cleanly indoors. **User feedback:** **None (`E0`)**. **Assumption:** Users will install a separate app instead of using free carrier VoWiFi when they already have a SIM. | Carrier VoWiFi solves indoor dead zones *for active SIM holders on supported handsets*. Call_Helper only beats VoWiFi for **SIM-less devices, unsupported OEM/MVNO combos, WAN-outage intercom, or multi-identity needs**. |
| **2** | **SIM-less communication** | "Verified P0 underserved niche" | **E4** (OTT SMS-OTP gating & GSMA usage gap) / **E3** (lab tech) / **E0** (market size) | **Global:** Wi-Fi-only tablets, retired phones, kiosks, laptops exist broadly. **India:** ~1.35–1.37B telephone subscribers & ~1.11B broadband users ([TRAI/PIB trends](https://www.pib.gov.in/), 2025–2026); GSMA documents a large "usage gap" driven by affordability/device constraints. **Lab:** SIM-less POCO F4 5G (`ABSENT,ABSENT`) registered & called over Wi-Fi (`E3`). **User feedback:** **None (`E0`)**. **Assumption:** Size of Indian SIM-less adult segment willing to adopt a non-MSISDN app (vs. email/Google Meet/FaceTime/Discord). | Note that **email- or username-based calling already exists** (FaceTime, Google Meet, Discord, Slack, Zoom, Signal usernames post-SMS-signup). Call_Helper's wedge is *SIM-less **phone-like** native ringing + offline LAN + optional bridgeable identity*, not "the only app without a SIM." |
| **3** | **Local LAN calling during WAN failure** | "Verified P1 strong B2B wedge" | **E3** (single-router lab tech) / **E0** (B2B purchase intent) | **Global/India:** Fiber cuts and ISP outages leave UPS-backed local Wi-Fi APs operational (`E4` networking fact). **Lab:** `aiortc` & browser↔browser worked with zero external requests (`E3`), *but* `lan_peer.py` is unauthenticated (`E2`, [EV-05](evidence/EV-05_defect_repro_offline_lan.txt)). **User feedback:** **None (`E0`)**. | Many enterprise Wi-Fi networks enable **AP/client isolation** and block multicast (`239.255.42.99` / `224.0.0.251`), breaking serverless peer discovery unless IT configures a LAN VLAN/mDNS reflector. |
| **4** | **Wi-Fi to cellular transition** | "Primary cause of VoIP drops; target `<500 ms` make-before-break" | **E4** (OS/ICE mechanics) / **E3** (10.2 s Wi-Fi drop lab) / **E0** (multi-OEM) | **Lab:** Single-device Wi-Fi toggle took **`10,236 ms`** to recover on Chrome/Asterisk (Phase 5B), vs. `992 ms` simulated ICE restart. **User feedback:** **None (`E0`)**. **Correction:** Sub-500 ms make-before-break requires **both** interfaces active concurrently + WebRTC `AndroidNetworkMonitor` / multi-network socket binding — **not yet verified on real hardware**. | Do not claim `<500 ms` handoff. `10.2 s` was measured on a DHCP drop in Chrome; native Android `IP→IP` recovery target remains **unproven (`E0`)** until Gate 2 `EXP-2`. |
| **5** | **Android background incoming calls** | "Fully solved via FCM + core-telecom" | **E3** (1 device, POCO F4 5G) / **E4** (OEM killer docs) / **E0** (multi-OEM) | **Lab:** POCO F4 5G in Deep Doze woke in `767 ms` (`FCM→REGISTER`) in Phase 15. **Global/India:** Xiaomi/MIUI, Oppo/ColorOS, Vivo, Samsung OEM killers aggressively restrict background apps; FCM throttles high-priority quotas. **User feedback:** **None (`E0`)**. | **Downgrade from "solved" to "single-device lab proof (`E3`)"**. Also, private DNS (`dns.adguard.com`) + Tailscale broke FCM (`PrivateDnsBroken`) in Phase 15, and JWT expiry without refresh breaks silent wake-ups over time (`DEF-21`). |
| **6** | **Internet connectivity & TURN dependency** | "~15–25% of calls need TURN" | **E4** (NAT/CGNAT reality) / **E3** (Coturn `relay` test) / **E0** (exact India %) | **Global:** RFC 4787/8445/8656 establish that dual symmetric NAT and UDP-blocking firewalls require TURN. **India:** Mobile CGNAT is widespread. **Lab:** Forced `relay` mode passed with `100` Coturn lines (`E3`). **Correction:** The "~15–25%" figure was **not backed by a cited primary measurement dataset** — mark as `E0` industry rule-of-thumb until measured on real Indian ISP/mobile networks. | Never cite "~15–25%" as a measured statistic. Only cite **qualitative necessity** + **our own future field telemetry** from `EXP-4` and beta cohorts. |
| **7** | **Offline identity & device pairing** | "High feasibility via Ed25519 + QR/SAS" | **E4** (RFC 8032 / DTLS-SRTP specs) / **E1** (design only) / **E0** (UX friction) | **Lab:** Current `offline-lan/lan_peer.py` has **zero** identity auth (`E2`, [EV-05](evidence/EV-05_defect_repro_offline_lan.txt)). **Global:** Briar/Signal/Matrix prove cryptographic key verification works technically, *but* users rarely compare SAS strings in practice (`E4` usable-security literature). | Separate **authentication** (Ed25519 signature over DTLS fingerprint), **first-contact trust** (QR / cached directory / TOFU), **key custody** (AndroidKeyStore), and **account recovery** (currently completely unsolved for SIM-less users!). |
| **8** | **Browser-based guest calling** | "Zero-install frictionless growth loop" | **E3** (logged-out Android Chrome) / **E0** (conversion/adoption) | **Lab:** `/c/<token>` loaded in `2,005 ms`, connected in `7,677 ms`, returned `HTTP 410` after hangup (`E3`). **Limitation:** Browsers **cannot** act as offline LAN discovery peers (no raw UDP/multicast sockets; Chrome LNA prompts gate local connections). | Excellent **online** low-friction feature (Tier 2), *not* a replacement for native mobile incoming-call ringing (browsers cannot reliably receive background wake-ups when closed). |
| **9** | **PSTN termination & Indian regulatory boundaries** | "Sandbox allows B2B/ad-subsidized trials; dynamic DID pooling exemptible" | **E4** (`G.S.R. 905(E)`, TRAI 17th Amendment, DoT UL/UL-VNO) | **India (Primary Gazette):** *Telecommunications (Regulatory Sandbox) Rules, 2026* (**`G.S.R. 905(E)`**, notified **Oct 21, 2026**, draft `G.S.R. 736(E)` Nov 27, 2024): **₹10,000 non-refundable fee**, **up to 24 months** (+12 mo extensions), **exemptions are case-by-case (never automatic)**, TRAI consulted if TRAI Act affected, **test users participate voluntarily with prior consent, CANNOT be charged fees, and sandbox services CANNOT be commercially sold** ([DoT](https://dot.gov.in/), [LiveMint](https://www.livemint.com/), [GKToday](https://www.gktoday.in/)). **TRAI NLD Carriage Ceiling:** *IUC (17th Amendment)* cuts ceiling **₹0.35 → ₹0.06/min eff. Jan 1, 2027** ([PIB](https://www.pib.gov.in/)). **DoT Internet Telephony / UL-VNO:** mobile numbering series, **no CLIR**, **mandatory Public IP in CDRs** (plus lat/long where feasible), **unambiguous `112` disclosure** ([DoT/SARAS](https://www.saras.gov.in/)). | **CRITICAL CORRECTION:** Prior report blurred sandbox testing and commercial B2B cross-subsidy. Under `G.S.R. 905(E)`, **commercial selling/charging is prohibited inside the sandbox**. Also, current Call_Helper `call_detail_records` **does NOT yet record originating/terminating Public IP or lat/long** — non-compliant for DoT Internet Telephony! |
| **10** | **Commercial viability of low-cost IP calling** | "4.33% B2B breaks even on ₹7.14/MAU/mo" | **E1** (spreadsheet model `economics_model.py`) / **E0** (real conversion, ARPU, churn, eCPM) | **Lab/Model:** Opus measured `~24.5 kbps` (`595.3 KB/min` wire). `economics_model.py` computes hypothetical unit cost under assumed 85% IP offload, 25:1 DID pooling, and `₹0.09/min` UL-VNO all-in. **User feedback / market data:** **None (`E0`)** for `4.33%` B2B conversion, `₹6/MAU/mo` ad yield, or real customer acquisition cost (CAC). | **Treat `economics_model.py` as sensitivity math, NOT validated business viability.** Free PSTN subsidy remains **unproven (`E0`)** until commercial conversion and legal DID pooling are validated. |

---

## 1. Product Mission & Competitive Differentiation

### Mission
Call_Helper's mission is to provide **resilient, SIM-independent, connectivity-aware voice communication** that gracefully uses the best viable communication path available — local Wi-Fi without internet, private/internet IP, TURN-relayed IP, 1-tap web guest links, and (only where legally authorized and partnered) conventional telephony breakout.

### Clear Distinction From Existing Categories

| Category | Examples | Core Dependency | How Call_Helper Differs (If Built Correctly) |
| --- | --- | --- | --- |
| **Traditional cellular calling** | Jio / Airtel / BSNL VoLTE | Active paid SIM + licensed RF towers | Works on **SIM-less Wi-Fi devices** and inside cellular dead zones (cannot replace cellular `112` or off-Wi-Fi mobile coverage). |
| **Carrier VoWiFi** | Jio Wi-Fi Calling / Airtel Wi-Fi Calling | Active SIM + carrier IMS + OEM whitelist | Requires **no carrier SIM**; adds WAN-outage local LAN intercom and 1-tap browser guest calls. Loses to VoWiFi for seamless native cellular `112` and operator-backed handover. |
| **OTT communication apps** | WhatsApp, Signal, Telegram, Discord | Usually SMS OTP (WhatsApp/Telegram) + always-on cloud servers + both sides installed | **Zero SMS OTP** cryptographic identity; **local LAN mode when internet dies**; **1-tap web guest links** without forcing install. |
| **Enterprise PBX systems** | FreePBX, 3CX, Cisco CUCM | Managed IT server + static LAN/VPN + desk phones | Targets lightweight mobile/SIM-less endpoints with built-in NAT/TURN resilience, Ed25519 keys, and zero-WAN fallback. |
| **Software intercoms** | Zello, Mumble, RTS | Push-to-talk (half-duplex) or central server | Full-duplex phone-like **native OS lock-screen ringing** (`core-telecom`) + serverless local LAN discovery. |
| **Mesh messaging apps** | Briar, Meshtastic, Bitchat | Bluetooth/LoRa/Wi-Fi Direct text & store-and-forward | Call_Helper **does not confuse mesh text with live voice**: prioritizes real-time IP/LAN voice where Wi-Fi exists, reserving DTN for async clips. |
| **Internet telephony (VoIP) providers** | Skype (retired), Plivo, Twilio, Vonage | Paid DID/trunk billing + regulatory license + internet | Call_Helper is **IP-first / local-first** software; PSTN breakout is an optional, partner-authorized, sandbox-gated tier, not the core product. |

---

## 2. Problem Discovery Across 10 Target Environments

| Environment | User Group | Actual Communication Problem | Frequency & Impact | Existing Solution | Existing Solution Limitations | Required Connectivity | Potential Call_Helper Capability | Practical Adoption Barriers | Evidence Grade | Unresolved Research Questions |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **1. Homes with indoor dead zones** | Families, WFH workers in high-rises/basements | Dropped/missed cellular calls despite fiber Wi-Fi | Daily; high annoyance | Carrier VoWiFi, WhatsApp | VoWiFi needs active SIM + OEM support; WhatsApp requires app + SMS | Home Wi-Fi + WAN | SIM-less Wi-Fi calling + 1-tap guest links | Why leave WhatsApp/VoWiFi if already working? | **E4** (RF) / **E0** (demand) | What % of Indian WFH households hit VoWiFi failures? |
| **2. Wi-Fi-only mobile devices** | Students, kids, elderly using retired phones/tablets | Cannot receive/make phone-like calls without buying a SIM recharge | Daily; moderate–high | Google Meet, FaceTime, Discord | Locked to ecosystems or lack native incoming-call feel; poor cross-OS reach | Wi-Fi + WAN | Ed25519 SIM-less identity + `core-telecom` ringing + guest links | Onboarding friction, battery/OEM killing, contact discovery without phone book | **E4** (SIM/broadband gap) / **E0** (willingness) | How do SIM-less users want contacts discovered safely without uploading phone books? |
| **3. Campuses (colleges, schools)** | Admin, security, hostel wardens, students | Dead zones in labs/basements; cellular saturation during events; ISP downtime | Weekly–daily; medium–high | Walkie-talkies, WhatsApp groups, PBX | Walkie-talkies lack private 1:1 calling; WhatsApp dies on ISP cut | Campus Wi-Fi LAN (with or without WAN) | Tier 1 authenticated LAN + Tier 2 IP directory | **AP/client isolation** on campus Wi-Fi; MDM/IT approval | **E4** (Wi-Fi isolation) / **E0** (pilot) | Do target campuses allow mDNS/inter-client traffic on staff VLANs? |
| **4. Residential communities / RWAs** | Guards, facility staff, residents | Poor lift/basement signal; costly SIMs for every gate/guard phone | Daily; medium | Intercom cabling, WhatsApp, MyGate | Wired intercoms break/cost lakhs; vendor apps lock into ads/fees | Society Wi-Fi + LAN | Dedicated guard/gate SIM-less Wi-Fi terminals + WAN-outage LAN backup | Replacing entrenched society apps; router coverage in lifts/basements | **E0** | Are RWAs willing to pay ₹X/mo for Wi-Fi-only intercom backup? |
| **5. Factories & warehouses** | Floor supervisors, forklift/maintenance crews | Thick metal walls block cellular; noisy/dusty environment; ISP cuts | Daily; **high safety/ops impact** | Two-way radios (UHF/VHF), DECT | Expensive licenses/handsets; no mobile integration; half-duplex | Industrial Wi-Fi | Authenticated LAN full-duplex + PTT fallback + rugged Android | Industrial RF roaming handoff; noisy-floor audio; hardware certifications | **E4** (RF physics) / **E0** (buyer intent) | Is Wi-Fi coverage continuous across target warehouses? |
| **6. Hospitals & clinics** | Nurses, doctors, ward staff | Cellular dead zones (MRI/X-ray/basements); cannot expose personal SIM numbers | Daily; **high clinical impact** | Cisco/Avaya Wi-Fi phones, pagers, WhatsApp | Proprietary Wi-Fi phones cost $500+; WhatsApp violates clinical privacy/audit | Hospital Wi-Fi LAN | Private self-hosted LAN + IP calling, zero personal SIM exposure, audit CDRs | Strict healthcare privacy/compliance, HIPAA/DPDP, multi-AP roaming, hardware reliability | **E4** (clinical Wi-Fi VoIP need) / **E0** (Call_Helper fit) | What audit/SLA requirements block pilot adoption in small clinics? |
| **7. Rural & remote communities** | Villagers, ASHA workers, panchayat offices | Weak/zero cellular macro coverage despite BharatNet/community Wi-Fi hotspots | Daily; high social impact | Walk to tower range; public Wi-Fi + WhatsApp | WhatsApp fails when village backhaul drops; SMS OTP impossible with no tower | Community Wi-Fi (intermittent WAN) | Offline LAN intra-village voice + store-and-forward voice clips | Device cost, literacy/UI simplicity, power cuts killing Wi-Fi APs | **E4** (GSMA usage gap) / **E0** (usability) | Can non-English/low-literacy users pair keys via QR or PIN? |
| **8. Disaster-response environments** | First responders, volunteers, stranded residents | Total cellular + fiber + grid power collapse | Rare; **extreme life-safety impact** | VHF/HAM radio, satellite phones, Meshtastic | Expensive hardware; untrained public; zero consumer smartphone reach | Battery-only handsets (no router!) | 1-hop Wi-Fi Aware/Direct voice + **BLE/Direct store-and-forward voice notes** | **No router**, OS restrictions, rapid battery drain, cannot claim emergency `112` replacement | **E4** (disaster telecom failures) / **E0** (field test) | What fraction of local Android phones actually support Wi-Fi Aware? |
| **9. Commuters & mobile workers** | Delivery riders, sales reps, field engineers | Frequent Wi-Fi ↔ 4G/5G handoffs, CGNAT, cafés blocking UDP | Daily; medium–high | Cellular VoLTE, WhatsApp | VoIP drops on IP switch; corporate Wi-Fi kills UDP | Mixed Wi-Fi + mobile data | Native `NetworkCallback` + ICE restart + TURN/TLS `:443` | Cellular billing still exists; WhatsApp already retries reasonably well | **E4** (NAT/mobility) / **E3** (single-phone drop) | Does Call_Helper meaningfully beat WhatsApp/Meet reconnect in real roaming trials? |
| **10. Orgs needing LAN comms during WAN outages** | Small offices, retail chains, labs, banks (internal desk coordination) | Single-ISP fiber cut halts cloud VoIP (Zoom/Teams/Slack) | Periodic (monthly–quarterly); **high downtime cost** | Mobile hotspots, personal SIM calls | Ad-hoc, unlogged, fails in basements, costs personal data/airtime | Existing office LAN/Wi-Fi | Automatic fallback to local LAN server/P2P while WAN is down | Dual-path admin simplicity; must work seamlessly inside existing firewall rules | **E4** (ISP outage cost) / **E0** (buyer WTP) | Will IT deploy a tiny Docker/Raspberry Pi LAN relay for zero-WAN continuity? |

---

## 3. Detailed User Scenarios (Scenarios A–F)

### Scenario A — Indoor Dead Zone (Wi-Fi ON, Cellular 0 Bars)
- **Setup:** User sits in a basement apartment with broadband Wi-Fi (`WAN=UP`) and no cellular signal.
- **Who can reach them:**
  - *Other Call_Helper users (`ROUTE_FREE_IP`):* Yes, via WebRTC/IP if the app is foregrounded OR woken via FCM high-priority data-only push (subject to OEM background limits and Private DNS compatibility).
  - *Logged-out strangers:* Yes, via an active 1-tap guest link (`/c/<token>`).
  - *Regular cellular callers (non-app):* **Only** if the user holds an authorized, partner-issued DID forwarding into Call_Helper via a licensed UL-VNO/carrier — **not** possible purely SIM-less without a licensed number.
- **Key limit:** Emergency `112` calls cannot reliably reach PSAPs with verified location; the app must display an unambiguous `112` disclaimer and hand off to the native OS dialer if any cellular radio exists.

### Scenario B — SIM-less Device (Wi-Fi-Only Phone / Tablet)
- **Onboarding:** Installs app → generates local Ed25519 identity keypair (must work on **API 26–36**, not only API 33+ Conscrypt!) → signs up via username/email or keypair challenge (**zero SMS OTP**).
- **Contact discovery:** Currently **no automated discovery** (only knows account codes/virtual DIDs manually). Future safe options: QR exchange, shareable invite link, or opt-in mutual handle lookup (never silent SMS/phone-book scraping).
- **Outgoing calls:** Can reach any registered Call_Helper account or guest link over Wi-Fi. PSTN calls require Phase B regulatory authorization + eKYC.
- **Account recovery (critical gap):** If the SIM-less phone is lost/factory-reset, the `AndroidKeyStore`-wrapped Ed25519 private key is permanently lost. **Recovery mechanism is currently undefined** (requires encrypted recovery phrase/paper QR, passkey cloud backup, or trusted multi-device cross-signing).

### Scenario C — Internet Failure (WAN DOWN, Local Wi-Fi Router UP)
- **What fails immediately:** `control-api` (if cloud-hosted), FCM push, Coturn public relay, external STUN, `asterisk-core` (if cloud-hosted), and browser guest links.
- **What CAN continue to work:**
  - **Same-subnet native Android ↔ Android calls** via mDNS/DNS-SD discovery (`NsdManager`) + **Ed25519-signed direct WebRTC (`iceServers=[]`)** — **only if** the Wi-Fi AP allows client-to-client traffic (no AP isolation) and passes multicast.
  - **With a tiny on-premise local node (Raspberry Pi / office server):** Full local LAN PBX/directory calling works even *with* VLAN segmentation or AP isolation, because clients talk unicast to the local node.
- **Browser reality (Part E correction):** A **standard web browser cannot do serverless LAN discovery** on its own — JS has **no raw UDP/multicast socket API**, WebRTC masks local IPs with UUID `.local` mDNS hostnames, **Chrome's Local Network Access (LNA)** spec gates Public→Local/Loopback connections behind an explicit permission prompt ([Chrome Developers](https://developer.chrome.com/), [ChromeStatus](https://chromestatus.com/)), and iOS/Android/macOS enforce OS-level "Local Network" prompts. Therefore, offline browser calling works **only** when pointed at a local LAN HTTP/HTTPS node (like `lan_peer.py` or an on-prem mini-server) via IP/QR/mDNS hostname — never pure browser-to-browser serverless discovery.

### Scenario D — Roaming Connectivity (Interface Change / Mid-Call Drop)
- **Transient blip (<2 s):** Opus in-band FEC + PLC + adaptive jitter buffer absorb brief packet loss without dropping signaling.
- **Wi-Fi ↔ Cellular switch (IP change):**
  - *Native Android (possible with engineering):* `ConnectivityManager.NetworkCallback` detects the new interface; **if** the WebRTC stack (`AndroidNetworkMonitor`) observes both networks and supports `Network.bindSocket()` + `GATHER_CONTINUALLY` / ICE restart, the call can migrate in `~0.5–3 s` (**must be proven in Gate 2 `EXP-2`**; not implemented in current APK!).
  - *Web browser:* `RTCPeerConnection.restartIce()` recovers after OS switches default route (measured `992 ms` simulated, `10,236 ms` on real DHCP Wi-Fi toggle).
- **Permanent IP loss (callee leaves Wi-Fi into SIM-only elevator):** Only **server-anchored B2BUA rescue** (Asterisk ARI holding Caller A with comfort tone while originating an authorized PSTN fallback leg) keeps the session alive — producing a **4–8+ second hold gap**, *not* a seamless handover.

### Scenario E — Guest Communication (1-Tap Browser Link)
- **Flow:** Authenticated caller creates a single-use 128-bit URL (`/c/<token>`, 10-min TTL) → sends via SMS/WhatsApp/email/QR → stranger taps link → grants mic permission → browser connects WSS with ephemeral `guest_*` creds → rings creator directly (locked against toll fraud).
- **Limitations:** Requires internet on both ends; caller's browser/device must be reachable; post-hangup link expires (`HTTP 410 Gone`). **Real-world risk:** In-app browsers (WhatsApp/Instagram WebView) frequently block `getUserMedia` mic permissions or restrict WebRTC — requires UX fallback ("Open in Chrome/Safari").

### Scenario F — No Router (Two Devices, Zero Wi-Fi AP)
- **Viable today (1-hop, Android↔Android):**
  - *Wi-Fi Aware / NAN (`API 26+`):* Direct discovery + data path without breaking existing Wi-Fi, **but** hardware/driver support is fragmented across midrange Android phones and unsupported for cross-OS iOS interoperability.
  - *Wi-Fi Direct (`WifiP2pManager`):* Wider Android support, creates temporary Group Owner AP, **but** triggers OS confirmation prompts, can disrupt existing Wi-Fi internet, and is Android-only.
- **Not viable today (cross-OS or multi-hop live voice):**
  - *BLE:* Discovery/small signaling payloads only — cannot sustain full-duplex toll-grade voice.
  - *Multi-hop Wi-Fi/BLE mesh:* Cumulative contention, jitter, and route churn break live real-time conversation. **Use store-and-forward compressed Opus voice notes (6–12 kbps) + text instead.**

---

## 4. Exact Product Boundary Definitions

These definitions are normative across engineering, docs, and any future external communication:

1. **SIM-independent identity:** A user/device account whose cryptographic authentication and session lifecycle do **not** require a SIM card, IMSI, MSISDN, or SMS OTP. *(Does not imply exemption from eKYC if PSTN access is ever enabled.)*
2. **Offline LAN calling:** Real-time encrypted voice over a **shared local Wi-Fi/Ethernet router or switch with zero WAN/internet connectivity**, using direct peer-to-peer or on-prem local signaling. *(Requires inter-client LAN reachability; does not work across AP-isolated guest Wi-Fi.)*
3. **Router-free direct calling:** Device-to-device communication with **no router/AP present**, using Wi-Fi Direct or Wi-Fi Aware (1-hop). *(Hardware/OS-dependent; distinct from Offline LAN calling.)*
4. **Private IP calling:** Real-time voice between registered endpoints over reachable IP networks (corporate LAN, VPN/Tailscale, or internet) using direct host/srflx ICE paths at zero carrier-termination cost. *(Still incurs server/bandwidth operating cost in production.)*
5. **TURN-relayed calling:** Real-time WebRTC media relayed through a TURN server (UDP or TLS/TCP `:443`) because symmetric NAT or strict firewalls block direct peer-to-peer UDP. *(Consumes egress bandwidth budget.)*
6. **Browser guest calling:** Single-use, short-TTL WebRTC call initiated by a recipient without installing an app or creating an account, scoped strictly to the link creator. *(Online only; requires mic permission in a capable browser.)*
7. **Authorized PSTN connectivity:** Outbound/inbound calls touching conventional mobile/landline networks **exclusively** via a licensed TSP / UL-VNO interconnect with valid CLI, eKYC/CAF, CDR IP logging, and lawful compliance. *(Deferred behind regulatory approval; never "free" without explicit subsidy.)*
8. **Active-call recovery:** Restoring media on the **same logical call leg** after a transient blip or IP change (e.g., Opus FEC/PLC, ICE restart, WSS reconnect). *(Typical gap: `0.2–3 s` for transient/MBB, up to `10+ s` on DHCP reset.)*
9. **Active-call continuity:** Preserving an active conversation across a **permanent loss of one communication path** by bridging an **alternate leg** (e.g., Wi-Fi IP → cellular/PSTN leg via B2BUA ARI). *(Note: A **4–8 second B2BUA bridge swap with comfort hold audio is "zero-drop call rescue," NOT "seamless handover."** Reserve "seamless" strictly for `<300 ms` unnoticeable interruption.)*
10. **Store-and-forward communication:** Asynchronous delivery of compressed text or voice clips (DTN) when no real-time end-to-end path exists (e.g., multi-hop disaster/rural). *(Explicitly distinct from real-time telephony.)*

---

## 5. Problem-to-Feature Prioritization Matrix

Scoring: **1 = worst/hardest/lowest, 5 = best/easiest/highest** *(for Cost, Adoption Friction, Regulatory Dependency, Time to Validate: 5 = cheapest / lowest friction / lowest regulatory barrier / fastest to validate)*. Total max = **40**.

| Use Case | Impact | Freq | Tech Feas | Cost Eff | Low Friction | Diff | Low Reg Risk | Fast Val | **Total / 40** | **Revised Priority** | Change vs. Prior Report |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Reliable SIM-less Wi-Fi IP + Native Ringing (Core Engine)** | 4 | 4 | 4 | 4 | 3 | 4 | 5 | 4 | **32** | **P0** | Maintained *(must replace fragile custom Android SIP first)* |
| **Campus / Clinic / Facility Offline LAN Intercom (WAN-outage)** | 5 | 4 | 4 | 5 | 4 | 5 | 5 | 4 | **36** | **P0 (Top Wedge!)** | **Promoted P1 → P0** *(strongest zero-reg B2B differentiation!)* |
| **1-Tap Browser Guest Links (Online)** | 4 | 4 | 5 | 4 | 5 | 4 | 5 | 5 | **36** | **P0** | **Promoted P2 → P0** *(already works, zero reg, viral entry)* |
| **Indoor Dead-Zone Wi-Fi Calling (IP-only / B2B)** | 4 | 5 | 4 | 4 | 3 | 3 | 5 | 4 | **32** | **P1** | **Adjusted P0 → P1** *(competes with free carrier VoWiFi for SIM holders)* |
| **Adaptive Network Recovery (`IP→IP` + TURN-443)** | 4 | 4 | 3 | 3 | 5 | 4 | 5 | 3 | **31** | **P1** | Maintained *(depends on Gate 2 `EXP-2` / `EXP-4`)* |
| **Active-Call Continuity (`IP→PSTN` ARI Rescue)** | 4 | 3 | 3 | 2 | 4 | 5 | 2 | 2 | **25** | **P2** | **Deferred** *(needs ARI + licensed PSTN)* |
| **Router-Free 1-Hop Voice (Wi-Fi Aware/Direct) + DTN Clips** | 4 | 2 | 2 | 5 | 2 | 5 | 4 | 2 | **26** | **P2 (R&D)** | Maintained *(verify hardware matrix in `EXP-5`)* |
| **Ad/B2B-Subsidized "Free PSTN to Any Mobile"** | 5 | 5 | 3 | 1 | 5 | 4 | 1 | 1 | **25** | **P3 (Gated)** | Maintained *(legally & economically blocked until DoT/UL-VNO)* |
| **Multi-Hop Mesh Live Real-Time Voice** | 3 | 1 | 1 | 5 | 1 | 3 | 4 | 1 | **19** | **REJECT** | Rejected *(physics/contention infeasible; use DTN voice clips)* |

---

## 6. Product Strategy

1. **First Target User Segment:** **Organizations and closed communities with weak indoor cellular signal, Wi-Fi-only devices, or critical ISP-outage continuity needs** — specifically *small clinics, hospitals (staff wings), factories/warehouses, college campuses, and residential societies/security desks* — **not** general Indian consumers seeking "free mobile calls."
2. **First Product Use Case:** **Authenticated, SIM-less Wi-Fi + Zero-Internet LAN Voice Intercom with 1-Tap Guest Links** (using existing cheap Android phones/tablets as terminals, zero SIM recharge, survives ISP fiber cuts, zero regulatory licensing barrier).
3. **Minimum Useful Product (MUP — Zero PSTN):**
   - Reliable native Android app (API 26–36) + Web dialer with real, non-fragile signaling (decided at Gate 3).
   - Cryptographic SIM-less identity with safe recovery (QR/recovery phrase).
   - Authenticated Offline LAN calling (Ed25519-signed DTLS fingerprints + optional tiny LAN relay box for AP-isolated networks).
   - Online Private IP + TURN-443 calling + native `core-telecom` wake-up + 1-tap browser guest links.
4. **Features That Must Be Deferred:** Real PSTN breakout, dynamic DID pooling, ad-subsidy engines, multi-hop live mesh, iOS CallKit (until commercial traction justifies $99/yr + Mac signing), and AI/ML inside the call-switching loop.
5. **Features Requiring Separate Regulatory Track:** Anything connecting to Indian PSTN/PLMN numbers, dynamic E.164 DID pooling, `112` PSAP routing, and commercial telecom resale — gated behind **formal Indian telecom counsel review**, **UL-VNO MOU**, and **DoT Regulatory Sandbox (`G.S.R. 905(E)`)** (remembering commercial charging is forbidden *during* the sandbox!).
6. **Strongest Evidence-Backed Initial Proposition:** *"Turn any Wi-Fi phone or tablet into a reliable, encrypted, SIM-less voice terminal that rings natively like a phone, keeps working inside your facility when the internet goes down, and lets external visitors call in from a single browser link — zero SIM cards required."* *(Notice: zero false promises about free PSTN, zero regulatory risk, and verifiable user value to test in real interviews immediately.)*
