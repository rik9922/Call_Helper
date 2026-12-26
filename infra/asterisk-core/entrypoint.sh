#!/bin/sh
set -eu

mkdir -p /etc/asterisk /var/log/asterisk/cdr-csv

sed \
  -e "s|\${HOST_LAN_IP}|${HOST_LAN_IP}|g" \
  -e "s|\${SIP_DOMAIN}|${SIP_DOMAIN}|g" \
  -e "s|\${SIP_PASS_1001}|${SIP_PASS_1001}|g" \
  -e "s|\${SIP_PASS_1002}|${SIP_PASS_1002}|g" \
  -e "s|\${SIP_PASS_1003}|${SIP_PASS_1003}|g" \
  -e "s|\${CLI_1001}|${CLI_1001}|g" \
  -e "s|\${CLI_1002}|${CLI_1002}|g" \
  -e "s|\${CLI_1003}|${CLI_1003}|g" \
  -e "s|\${TRUNK_AUTH_USER}|${TRUNK_AUTH_USER}|g" \
  -e "s|\${TRUNK_AUTH_PASS}|${TRUNK_AUTH_PASS}|g" \
  /opt/callhelper/pjsip.conf.tmpl > /etc/asterisk/pjsip.conf

sed \
  -e "s|\${POSTGRES_DB}|${POSTGRES_DB}|g" \
  -e "s|\${POSTGRES_USER}|${POSTGRES_USER}|g" \
  -e "s|\${POSTGRES_PASSWORD}|${POSTGRES_PASSWORD}|g" \
  /opt/callhelper/odbc.ini.tmpl > /etc/odbc.ini

sed \
  -e "s|\${POSTGRES_USER}|${POSTGRES_USER}|g" \
  -e "s|\${POSTGRES_PASSWORD}|${POSTGRES_PASSWORD}|g" \
  /opt/callhelper/res_odbc.conf.tmpl > /etc/asterisk/res_odbc.conf

sed \
  -e "s|\${ASTERISK_ARI_USER}|${ASTERISK_ARI_USER}|g" \
  -e "s|\${ASTERISK_ARI_PASS}|${ASTERISK_ARI_PASS}|g" \
  /opt/callhelper/ari.conf.tmpl > /etc/asterisk/ari.conf

# Make readable TLS cert copies in case Asterisk runs as non-root
mkdir -p /tmp/certs
cp /etc/asterisk/certs/localhost+lan.pem /tmp/certs/localhost+lan.pem
cp /etc/asterisk/certs/localhost+lan-key.pem /tmp/certs/localhost+lan-key.pem
chmod 644 /tmp/certs/localhost+lan.pem /tmp/certs/localhost+lan-key.pem

exec asterisk -f -vvvg
