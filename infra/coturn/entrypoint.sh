#!/bin/sh
set -eu

sed \
  -e "s|\${HOST_LAN_IP}|${HOST_LAN_IP}|g" \
  -e "s|\${TURN_REALM}|${TURN_REALM}|g" \
  -e "s|\${TURN_AUTH_SECRET}|${TURN_AUTH_SECRET}|g" \
  /etc/coturn/turnserver.conf.tmpl > /tmp/turnserver.conf

exec turnserver -c /tmp/turnserver.conf
