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

# Phase 9: Optional pluggable real Wi-Fi-to-SIM SIP trunk (active only when TRUNK_MODE=real_sip)
TRUNK_MODE_VAL="${TRUNK_MODE:-mock}"
if [ "${TRUNK_MODE_VAL}" = "real_sip" ] && [ -n "${REAL_SIP_HOST:-}" ]; then
  REAL_PORT="${REAL_SIP_PORT:-5061}"
  REAL_TRANS="${REAL_SIP_TRANSPORT:-tls}"
  REAL_FROM="${REAL_SIP_FROM_DOMAIN:-${REAL_SIP_HOST}}"
  if [ "${REAL_TRANS}" = "tls" ]; then
    PJSIP_TRANS="transport-tls"
    MEDIA_ENC="sdes"
    cat <<'EOF' >> /etc/asterisk/pjsip.conf

; ---------------- Phase 9 Client TLS Transport (Real SIP Trunk) ----------------
[transport-tls]
type=transport
protocol=tls
bind=0.0.0.0:0
method=tlsv1_2
ca_list_file=/etc/ssl/certs/ca-certificates.crt
verify_server=yes
EOF
  else
    PJSIP_TRANS="transport-udp"
    MEDIA_ENC="no"
  fi

  REAL_AUTH_LINES=""
  if [ -n "${REAL_SIP_USER:-}" ] && [ -n "${REAL_SIP_PASS:-}" ]; then
    REAL_AUTH_LINES="outbound_auth=real-pstn-trunk-auth
from_user=${REAL_SIP_USER}"
  fi

  cat <<EOF >> /etc/asterisk/pjsip.conf

; ---------------- Phase 9 Pluggable Real PSTN Trunk ----------------
[real-pstn-trunk]
type=aor
contact=sip:${REAL_SIP_HOST}:${REAL_PORT}
qualify_frequency=30

[real-pstn-trunk]
type=identify
endpoint=real-pstn-trunk
match=${REAL_SIP_HOST}

[real-pstn-trunk]
type=endpoint
context=from-internal
transport=${PJSIP_TRANS}
disallow=all
allow=opus,ulaw,alaw
aors=real-pstn-trunk
from_domain=${REAL_FROM}
direct_media=no
rtp_symmetric=yes
force_rport=yes
rtp_timeout=30
rtp_timeout_hold=300
timers=yes
timers_min_se=90
timers_sess_expires=1800
media_encryption=${MEDIA_ENC}
trust_id_outbound=yes
send_pai=yes
send_rpid=yes
tos_audio=ef
cos_audio=5
${REAL_AUTH_LINES}
EOF

  if [ -n "${REAL_SIP_USER:-}" ] && [ -n "${REAL_SIP_PASS:-}" ]; then
    cat <<EOF >> /etc/asterisk/pjsip.conf

[real-pstn-trunk-auth]
type=auth
auth_type=userpass
username=${REAL_SIP_USER}
password=${REAL_SIP_PASS}

[real-pstn-trunk-reg]
type=registration
transport=${PJSIP_TRANS}
outbound_auth=real-pstn-trunk-auth
server_uri=sip:${REAL_SIP_HOST}:${REAL_PORT}
client_uri=sip:${REAL_SIP_USER}@${REAL_FROM}
retry_interval=60
expiration=300
EOF
  fi
  echo "Configured real-pstn-trunk (${REAL_TRANS}://${REAL_SIP_HOST}:${REAL_PORT})"
else
  echo "TRUNK_MODE=${TRUNK_MODE_VAL} — keeping ₹0 asterisk-mock-carrier active."
fi

# Make readable TLS cert copies in case Asterisk runs as non-root
mkdir -p /tmp/certs
cp /etc/asterisk/certs/localhost+lan.pem /tmp/certs/localhost+lan.pem
cp /etc/asterisk/certs/localhost+lan-key.pem /tmp/certs/localhost+lan-key.pem
chmod 644 /tmp/certs/localhost+lan.pem /tmp/certs/localhost+lan-key.pem

exec asterisk -f -g
