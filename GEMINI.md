# Call_Helper — Workspace Rules (Always-On)

This repository is a **₹0 local R&D project** on macOS Apple Silicon researching and building a **SIM-less, multi-number, Wi-Fi-first calling platform** (App-to-App, Offline LAN, and Hybrid Smart Routing with a simulated carrier trunk).

## Non-Negotiable Rules

1. **₹0 Cost Strictly Enforced**
   - All infrastructure must run locally on macOS Apple Silicon using `linux/arm64` container images via OrbStack (Docker).
   - Never introduce paid SaaS APIs, cloud-hosted SIP trunks, managed databases, paid TURN relays, or credit-card-gated services.
   - Use free/open-source local equivalents only (Kamailio, Asterisk, Coturn, PostgreSQL, Redis, FastAPI, Next.js, SIP.js, `mkcert`, `sngrep`, `tshark`).

2. **Zero SMS OTP**
   - Every identity, signup, login, and device-registration flow must work on **SIM-less, Wi-Fi-only devices**.
   - Never depend on SMS OTP, cellular carrier IMSI/MSISDN checks, or SIM-bound authentication. Use passkeys/WebAuthn, email/magic-link (local Mailpit/dev sink), Ed25519 device keys, or signed JWT/SIP digests instead.

3. **Verification-First**
   - Never mark a phase, milestone, or fix complete until:
     - Config syntax checks pass (e.g., `kamailio -c`, Asterisk PJSIP/dialplan checks, JSON/YAML validation).
     - Containers report healthy via `docker compose ps` and relevant logs show no fatal errors.
     - Live checks/tests prove the feature actually works end-to-end (e.g., SIP registration/call trace, ICE connected + active RTP stats, API test output).
   - Always cite actual command output as evidence before claiming completion.

4. **Secrets & Environment Hygiene**
   - Store all local test credentials, SIP secrets, JWT keys, DB passwords, and environment variables in `.env` or `*.properties` files.
   - `.env`, `*.properties`, and `infra/certs/*.pem` / `*.key` must remain gitignored.
   - Always commit sanitized `.env.example` (and `*.properties.example`) templates whenever a new variable is introduced.
   - Never hardcode real or reusable credentials in source files, Compose YAML, docs, or skills.

## Project Layout

- `infra/` — Docker Compose stack, Kamailio, Asterisk, Coturn configs, and local `mkcert` TLS certs (`infra/certs/`).
- `control-api/` — FastAPI backend for SIM-less auth, multi-number pools, Private ENUM, and CDRs.
- `web-dialer/` — Next.js + React + Tailwind + SIP.js WebRTC client.
- `mobile-app/` — Native Kotlin + Jetpack Compose Android client (`androidx.core:core-telecom`, WebRTC Opus, Tink Ed25519).
- `docs/research/` — R&D findings, packet capture notes, RFC digests, cost & regulatory analysis.
- `.agents/rules/` & `.agents/skills/` — Workspace-specific agent rules and procedural runbooks.
