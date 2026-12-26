#!/bin/sh
set -eu

mkdir -p /etc/asterisk /var/log/asterisk/cdr-csv

sed \
  -e "s|\${SIP_DOMAIN}|${SIP_DOMAIN}|g" \
  -e "s|\${TRUNK_AUTH_USER}|${TRUNK_AUTH_USER}|g" \
  -e "s|\${TRUNK_AUTH_PASS}|${TRUNK_AUTH_PASS}|g" \
  /opt/callhelper/pjsip.conf.tmpl > /etc/asterisk/pjsip.conf

exec asterisk -f -vvvg
