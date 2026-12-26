#!/usr/bin/env bash
# Call_Helper — Cross-Wi-Fi Setup Helper using Tailscale (₹0, no VPS, WireGuard P2P UDP)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CERT_DIR="${REPO_ROOT}/infra/certs"
WIFI_IP="$(ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1")"

echo "=== Call_Helper Cross-Wi-Fi Tailscale Setup (₹0) ==="

if ! command -v tailscale >/dev/null 2>&1; then
  echo "Tailscale CLI not found."
  echo "Install free personal plan via Homebrew:"
  echo "  brew install --cask tailscale"
  echo "Then open Tailscale.app, sign in on your Mac and SIM-less phone, and re-run this script."
  exit 1
fi

TS_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
if [[ -z "${TS_IP}" ]]; then
  echo "Tailscale is installed but not connected. Run: tailscale up"
  exit 1
fi

echo "Mac Wi-Fi IP:     ${WIFI_IP}"
echo "Mac Tailscale IP: ${TS_IP}"

echo "=== Regenerating mkcert TLS cert with Tailscale SAN ==="
mkcert \
  -cert-file "${CERT_DIR}/localhost+lan.pem" \
  -key-file "${CERT_DIR}/localhost+lan-key.pem" \
  localhost 127.0.0.1 "${WIFI_IP}" "${TS_IP}" ::1

echo "=== Verifying SANs ==="
openssl x509 -in "${CERT_DIR}/localhost+lan.pem" -noout -text | grep -A 1 "Subject Alternative Name"

echo "=== Updating HOST_LAN_IP / CORS hint (non-destructive) ==="
echo "Keep infra/.env HOST_LAN_IP=${WIFI_IP} for same-Wi-Fi, or switch to ${TS_IP} for cross-Wi-Fi RTP testing."
echo "Add https://${TS_IP}:3000 to CORS_ORIGINS if calling control-api directly."

echo "=== Restarting TLS-terminating services ==="
docker compose -f "${REPO_ROOT}/infra/docker-compose.yml" --env-file "${REPO_ROOT}/infra/.env" \
  restart asterisk-core kamailio coturn

echo ""
echo "=== Remote SIM-less Phone Endpoints (over Tailscale) ==="
echo "  WebRTC Dialer:  https://${TS_IP}:3000"
echo "  Asterisk WSS:   wss://${TS_IP}:8089/ws"
echo "  Kamailio SIP:   ${TS_IP}:5060 (UDP/TCP) | ${TS_IP}:5061 (TLS)"
echo "  STUN/TURN:      stun:${TS_IP}:3478 | turn:${TS_IP}:3478"
echo "  Install rootCA: $(mkcert -CAROOT)/rootCA.pem (copy once to phone trust store)"
