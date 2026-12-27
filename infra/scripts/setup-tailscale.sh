#!/usr/bin/env bash
# Call_Helper Phase 8 — Dual-Network Setup Helper (NETWORK_MODE=lan|tailscale)
# ₹0, zero VPS, WireGuard P2P UDP via Tailscale + automatic mkcert SAN sync.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CERT_DIR="${REPO_ROOT}/infra/certs"
ENV_FILE="${REPO_ROOT}/infra/.env"
MODE="${1:-${NETWORK_MODE:-lan}}"
WIFI_IP="$(ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1")"
TS_IP=""

echo "=== Call_Helper Dual-Network Setup (mode=${MODE}) ==="

if command -v tailscale >/dev/null 2>&1; then
  TS_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
fi

if [[ "${MODE}" == "tailscale" ]]; then
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "ERROR: tailscale CLI not found. Install via: brew install tailscale"
    exit 1
  fi
  if [[ -z "${TS_IP}" ]]; then
    echo "Tailscale is installed but not logged in yet."
    echo "Run once in your terminal: sudo tailscaled (or brew services start tailscale) && tailscale up"
    echo "Approve the browser login URL, then re-run: $0 tailscale"
    exit 1
  fi
  EXTERNAL_MEDIA_IP="${TS_IP}"
elif [[ "${MODE}" == "lan" ]]; then
  EXTERNAL_MEDIA_IP="${WIFI_IP}"
else
  echo "Usage: $0 [lan|tailscale]"
  exit 1
fi

echo "Mac Wi-Fi IP:       ${WIFI_IP}"
echo "Mac Tailscale IP:   ${TS_IP:-<not connected>}"
echo "Selected MEDIA_IP:  ${EXTERNAL_MEDIA_IP}"

# Regenerate mkcert certificate covering localhost, 127.0.0.1, LAN IP, and optional Tailscale IP
SANS=("localhost" "127.0.0.1" "${WIFI_IP}")
if [[ -n "${TS_IP}" && "${TS_IP}" != "${WIFI_IP}" ]]; then
  SANS+=("${TS_IP}")
fi
SANS+=("::1")

echo "=== Regenerating mkcert TLS cert with SANs: ${SANS[*]} ==="
mkcert \
  -cert-file "${CERT_DIR}/localhost+lan.pem" \
  -key-file "${CERT_DIR}/localhost+lan-key.pem" \
  "${SANS[@]}"

echo "=== Verifying SANs ==="
openssl x509 -in "${CERT_DIR}/localhost+lan.pem" -noout -text | grep -A 1 "Subject Alternative Name"

# Non-destructively update NETWORK_MODE, HOST_LAN_IP, HOST_TAILSCALE_IP, EXTERNAL_MEDIA_IP in infra/.env
if [[ -f "${ENV_FILE}" ]]; then
  python3 - "$ENV_FILE" "$MODE" "$WIFI_IP" "$TS_IP" "$EXTERNAL_MEDIA_IP" <<'PY'
import pathlib, sys

env_path = pathlib.Path(sys.argv[1])
mode, wifi_ip, ts_ip, ext_ip = sys.argv[2:6]
updates = {
    "NETWORK_MODE": mode,
    "HOST_LAN_IP": wifi_ip,
    "HOST_TAILSCALE_IP": ts_ip,
    "EXTERNAL_MEDIA_IP": ext_ip,
}
lines = env_path.read_text().splitlines()
seen = set()
out = []
for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in stripped:
        key = stripped.split("=", 1)[0].strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
            continue
    out.append(line)
for k, v in updates.items():
    if k not in seen:
        out.append(f"{k}={v}")
env_path.write_text("\n".join(out) + "\n")
PY
  echo "Updated ${ENV_FILE} with NETWORK_MODE=${MODE}, EXTERNAL_MEDIA_IP=${EXTERNAL_MEDIA_IP}"
fi

echo "=== Recreating TLS / media services ==="
docker compose -f "${REPO_ROOT}/infra/docker-compose.yml" --env-file "${ENV_FILE}" \
  up -d --force-recreate asterisk-core coturn kamailio control-api

echo ""
if [[ "${MODE}" == "tailscale" ]]; then
  echo "=== Unplugged Cross-Wi-Fi Endpoints (NO adb reverse needed!) ==="
  echo "  WebRTC Dialer:  https://${TS_IP}:3000"
  echo "  Guest Links:    https://${TS_IP}:3000/c/<token>"
  echo "  Kamailio WSS:   wss://${TS_IP}:8443/ws"
  echo "  Signal WSS:     wss://${TS_IP}:8444/api/v1/ws/signal"
  echo "  Kamailio SIP:   ${TS_IP}:5061 (TLS) | 127.0.0.1:5060 (loopback-only)"
  echo "  STUN/TURN:      stun:${TS_IP}:3478 | turn:${TS_IP}:3478 | turns:${TS_IP}:5349"
  echo "  rootCA.pem:     $(mkcert -CAROOT)/rootCA.pem"
else
  echo "=== Local Wi-Fi LAN Endpoints ==="
  echo "  WebRTC Dialer:  https://${WIFI_IP}:3000"
  echo "  Kamailio WSS:   wss://${WIFI_IP}:8443/ws"
  echo "  Signal WSS:     wss://${WIFI_IP}:8444/api/v1/ws/signal"
  echo "  STUN/TURN:      stun:${WIFI_IP}:3478 | turn:${WIFI_IP}:3478 | turns:${WIFI_IP}:5349"
fi
