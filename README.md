# Call_Helper

**SIM-less, Wi-Fi-first, multi-path voice calling platform & R&D laboratory.**

Runs locally at **₹0** on macOS Apple Silicon (`linux/arm64` via OrbStack/Docker) with **zero SMS OTP** required.

## Architecture Program & Documentation
Start with the complete 10-document research, audit, PoC, and ADR program:
- **[docs/research/architecture-program/README.md](docs/research/architecture-program/README.md)** — Product discovery, full audit (`DEF-01`–`DEF-22`), Gate 2 PoCs (`EXP-1`–`EXP-6`), `ADR-01`–`ADR-06`, Master Blueprint, and Gates 4–10 Roadmap.
- [docs/research/gate10-validation-report.md](docs/research/gate10-validation-report.md) — Load bench, Chaos/DR drills, Phase 5B/14 re-verification, Gate 9 compliance prep, and master verifier results.
- [docs/research/dot-sandbox-technical-dossier.md](docs/research/dot-sandbox-technical-dossier.md) — DoT Regulatory Sandbox (`G.S.R. 905(E)`) technical dossier.
- [docs/research/lab-viability-report.md](docs/research/lab-viability-report.md) — Measured lab benchmarks.

## Repository Layout
- `infra/` — 9-container ARM64 Docker Compose stack (`postgres`, `redis`, `coturn`, `asterisk-core`, `asterisk-mock-carrier`, `asterisk-peer-voip`, `kamailio` `:8443/ws` with `tcpops.so`, `control-api`, `edge` Caddy `:8444`), Linux HA bundle (`infra/deploy-linux-ha/`), and master verifier (`infra/scripts/verify_all_gates.py`).
- `control-api/` — FastAPI control plane (SIM-less password & Ed25519 auth, rotating refresh tokens, device registry, Alembic `0001`–`0007`, Redis rate limiting, Private ENUM router, atomic PSTN budget reservations, ARI Stasis continuity orchestrator, guest links, optional FCM HTTP v1, `DEF-18` IP logging, DoT no-CLIR & `112` guards, DPDP consent/export APIs, SHA-256 WORM CDR CLI, and internal-only `/api/v1/metrics` JSON/Prometheus endpoint).
- `web-dialer/` — Next.js 16 + React 19 + Tailwind + SIP.js WebRTC client (`HttpOnly` session cookies, non-extractable IndexedDB Ed25519 keys, 1-tap guest links `/c/<token>`, `112` emergency banner, and **Privacy & Compliance** DPDP tab).
- `mobile-app/android/` — Native **Kotlin + Jetpack Compose** Android app (`com.callhelper.wifiphone`, `androidx.core:core-telecom`, `io.github.webrtc-sdk:android`, Google Tink Ed25519 API 26–36, Adaptive Path FSM, Offline LAN NSD+Ed25519, shared `EmergencyGuard` `112` native dialer handoff, DPDP consent/export card, optional FCM data-only Deep-Doze wake-up, and JVM unit tests).
- `offline-lan/` — Standalone Python `aiortc` zero-internet LAN WebRTC prototype (`mkcert` strict TLS + Ed25519-signed SDP/DTLS).
- `docs/research/` — Research reports, unit economics model, and architecture program.

## Quick Start & Master Verification (Local Lab)
1. Copy `infra/.env.example` → `infra/.env` and generate local random secrets.
2. Generate local TLS certs into `infra/certs/` via `mkcert` (`localhost`, `127.0.0.1`, LAN IP).
3. Start the ARM64 stack: `docker compose -f infra/docker-compose.yml up -d`.
4. Run one-command verification:
   - Fast suite (17 checks): `python3 infra/scripts/verify_all_gates.py --mode=fast`
   - Full suite (19 checks, adds Gate 10 50-call load & Chaos/DR drill): `python3 infra/scripts/verify_all_gates.py --mode=full`
   - Full + native Android APK suite (24 checks, zero `adb reverse`): `python3 infra/scripts/verify_all_gates.py --mode=full --with-android`
   - Complete suite + Chrome-CDP Phases 6–8 (27 checks, auto-tears down CDP tunnels): `python3 infra/scripts/verify_all_gates.py --mode=full --with-android --with-android-cdp`
   - Web unit tests & production build: `cd web-dialer && npm ci && npm test && npm run build`
   - Android unit tests & APK: `cd mobile-app/android && ./gradlew testDebugUnitTest lintDebug assembleDebug` *(builds cleanly even without `mkcert`)*

## External Compliance Note
All lab infrastructure runs locally at **₹0** (`TRUNK_MODE=mock`, `PUSH_PROVIDER=disabled`, `NETWORK_MODE=lan`). Commercial PSTN/UL-VNO activation (`TRUNK_MODE=real_sip`) remains externally gated on Indian telecom counsel and a DoT Regulatory Sandbox (`G.S.R. 905(E)`) order.

## Non-Negotiable Rules
See [GEMINI.md](GEMINI.md): ₹0 local ARM64 lab, zero SMS OTP, verification-first, and strict secrets hygiene (`.env`, certs, APKs, and Firebase JSONs remain gitignored).
