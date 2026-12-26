#!/bin/sh
set -eu

EFFECTIVE_IP="${EXTERNAL_MEDIA_IP:-${HOST_LAN_IP}}"
if [ "${NETWORK_MODE:-lan}" = "tailscale" ] && [ -n "${HOST_TAILSCALE_IP:-}" ]; then
  EFFECTIVE_IP="${HOST_TAILSCALE_IP}"
fi

sed \
  -e "s|\${EXTERNAL_MEDIA_IP}|${EFFECTIVE_IP}|g" \
  -e "s|\${HOST_LAN_IP}|${HOST_LAN_IP}|g" \
  -e "s|\${TURN_REALM}|${TURN_REALM}|g" \
  -e "s|\${TURN_AUTH_SECRET}|${TURN_AUTH_SECRET}|g" \
  /etc/coturn/turnserver.conf.tmpl > /tmp/turnserver.conf

echo "Coturn starting with NETWORK_MODE=${NETWORK_MODE:-lan} external-ip=${EFFECTIVE_IP}/172.28.0.50"
exec turnserver -c /tmp/turnserver.conf
