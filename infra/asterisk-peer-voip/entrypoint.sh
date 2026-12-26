#!/bin/sh
set -eu
mkdir -p /var/log/asterisk/cdr-csv
exec asterisk -f -vvvg
