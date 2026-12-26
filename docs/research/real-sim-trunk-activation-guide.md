# Real Wi-Fi-to-SIM Trunk Activation Guide (Optional, 5 Minutes)

> [!CAUTION]
> **Compliance & Cost Notice:** This repository defaults strictly to **`TRUNK_MODE=mock`** (₹0 local lab). Enabling `TRUNK_MODE=real_sip` connects to an external SIP trunk provider using **your own** trial/paid account. In **India**, terminating internet VoIP onto domestic PSTN/mobile numbers is strictly regulated by **TRAI / DoT (UL-VNO & toll-bypass rules)**. Use this pluggable connector **only** for authorized personal testing to your own verified mobile number inside `PSTN_ALLOWLIST_CSV`.

---

## Step 1: Choose a Free-Trial SIP Trunk Provider

Either option works with Call_Helper's standard PJSIP trunk (`real-pstn-trunk`):
- **Plivo** (~USD 10 free trial credit) — Zentrunk outbound SIP trunk (SIP TLS `5061` or UDP `5060`, auth credentials + verified Caller ID).
- **Twilio** (free trial credit) — Elastic SIP Trunking Termination URI (`<name>.pstn.twilio.com`, credential list + verified Caller ID; trial accounts only allow calls to verified numbers).

*(Never commit provider credentials to Git — store them strictly in gitignored `infra/.env`.)*

---

## Step 2: Configure `infra/.env` (5 Variables + Strict Guardrails)

Edit `infra/.env` locally (see `infra/.env.example` for the committed template):

```dotenv
# Switch from ₹0 mock carrier to your pluggable real SIP trunk
TRUNK_MODE=real_sip

# Provider SIP endpoint (example values — replace with yours)
REAL_SIP_HOST=your-trunk.pstn.twilio.com
REAL_SIP_PORT=5061
REAL_SIP_TRANSPORT=tls
REAL_SIP_USER=your_sip_username
REAL_SIP_PASS=your_sip_password
REAL_SIP_FROM_DOMAIN=your-trunk.pstn.twilio.com
REAL_SIP_CALLER_ID=+91XXXXXXXXXX

# Mandatory safety guardrails (do NOT leave blank in real_sip mode!)
PSTN_ALLOWLIST_CSV=+91YOUR_VERIFIED_TEST_SIM
PSTN_MAX_CALL_SECONDS=180
PSTN_DAILY_BUDGET_MINUTES=15
```

- **Allowlist lock:** Any number NOT listed in `PSTN_ALLOWLIST_CSV` is rejected with HTTP `403` (`PSTN_NUMBER_NOT_ALLOWLISTED`) and logged as `ROUTE_BLOCKED_PSTN`.
- **Per-call hard cutoff:** Asterisk enforces `Dial(..., L(PSTN_MAX_CALL_SECONDS * 1000))` — calls auto-hang up at 3 minutes (`180 s`).
- **Daily circuit breaker:** Once today's total `ROUTE_REAL_PSTN` `billsec` reaches `PSTN_DAILY_BUDGET_MINUTES` (`15 min`), further outbound calls are blocked automatically (`PSTN_DAILY_BUDGET_EXCEEDED`).

---

## Step 3: Restart Asterisk & Control API

```bash
docker compose -f infra/docker-compose.yml --env-file infra/.env \
  up -d --force-recreate asterisk-core control-api

python3 infra/scripts/verify_pstn_trunk.py
```

Confirm:
1. Top bar in `web-dialer` (`https://localhost:3000`) changes from **`Trunk: Mock Carrier (₹0 Lab)`** to **`Trunk: Live PSTN (Allowlist Protected)`**.
2. `pjsip show registrations` reports `Registered` (for registration-based trunks) and `pjsip show contacts` shows `real-pstn-trunk` `Avail`.

---

## Step 4: Place First Wi-Fi-to-SIM Call from SIM-less POCO F4 5G

1. Open `https://localhost:3000` (or `https://<TAILSCALE_IP>:3000` unplugged) on your SIM-less POCO F4 5G (`1002`).
2. Dial your allowlisted real mobile number (`+91YOUR_VERIFIED_TEST_SIM`).
3. Confirm it rings your physical SIM phone with your verified `REAL_SIP_CALLER_ID`, shows `ROUTE_REAL_PSTN` in **Call History**, and auto-terminates at `PSTN_MAX_CALL_SECONDS`.

---

## Step 5: Roll Back Immediately to ₹0 Lab Mode

```bash
# Set TRUNK_MODE=mock in infra/.env, then:
docker compose -f infra/docker-compose.yml --env-file infra/.env \
  up -d --force-recreate asterisk-core control-api
```
