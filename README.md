# Call_Helper

**SIM-less, Wi-Fi-first, multi-path voice calling platform & R&D laboratory.**

Runs locally at **₹0** on macOS Apple Silicon (`linux/arm64` via OrbStack/Docker) with **zero SMS OTP** required.

## Architecture Program & Documentation
Start with the complete 10-document research, audit, PoC, and ADR program:
- **[docs/research/architecture-program/README.md](docs/research/architecture-program/README.md)** — Product discovery, full audit (`DEF-01`–`DEF-22`), Gate 2 PoCs (`EXP-1`–`EXP-6`), `ADR-01`–`ADR-06`, Master Blueprint, and Gates 4–10 Roadmap.
- [docs/research/dot-sandbox-technical-dossier.md](docs/research/dot-sandbox-technical-dossier.md) — DoT Regulatory Sandbox (`G.S.R. 905(E)`) technical dossier.
- [docs/research/lab-viability-report.md](docs/research/lab-viability-report.md) — Measured lab benchmarks.

## Repository Layout
- `infra/` — Docker Compose stack (`postgres`, `redis`, `coturn`, `asterisk-core`, `asterisk-mock-carrier`, `asterisk-peer-voip`, `kamailio`, `control-api`), configs, and `.env.example`.
- `control-api/` — FastAPI control plane (SIM-less password & Ed25519 auth, rotating refresh tokens, device registry, Alembic migrations, Redis rate limiting, Private ENUM router, atomic PSTN budget reservations, guest links, optional FCM HTTP v1).
- `web-dialer/` — Next.js 16 + React 19 + Tailwind + SIP.js WebRTC client (`HttpOnly` session cookies, non-extractable IndexedDB Ed25519 keys, 1-tap guest links `/c/<token>`).
- `mobile-app/android/` — Native **Kotlin + Jetpack Compose** Android app (`com.callhelper.wifiphone`, `androidx.core:core-telecom`, `io.github.webrtc-sdk:android`, Google Tink Ed25519 API 26–36, optional FCM data-only Deep-Doze wake-up).
- `offline-lan/` — Standalone Python `aiortc` zero-internet LAN WebRTC prototype.
- `docs/research/` — Research reports, unit economics model, and architecture program.

## Quick Start (Local Lab)
1. Copy `infra/.env.example` → `infra/.env` and generate local random secrets.
2. Generate local TLS certs into `infra/certs/` via `mkcert` (`localhost`, `127.0.0.1`, LAN IP).
3. Start the ARM64 stack: `docker compose -f infra/docker-compose.yml up -d`.
4. Run migrations & tests:
   - `docker compose -f infra/docker-compose.yml --profile test run --rm control-api-test pytest -q`
   - `cd web-dialer && npm ci && npm run dev:https`
   - `cd mobile-app/android && ./gradlew lintDebug assembleDebug` *(builds cleanly even without `mkcert`)*

## Non-Negotiable Rules
See [GEMINI.md](GEMINI.md): ₹0 local ARM64 lab, zero SMS OTP, verification-first, and strict secrets hygiene (`.env`, certs, APKs, and Firebase JSONs remain gitignored).
