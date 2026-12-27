# Call_Helper — Production Backup, Recovery, Key Rotation & Pre-VAPT Runbook

> **Scope:** Operational runbook for the Linux HA deployment ([docker-compose.ha.yml](docker-compose.ha.yml)). Never commit `.env` or secret dumps.

## 1. Automated WORM PostgreSQL Backup (≥1-year retention for any Tier 3 / UL-VNO trial)

```bash
# Daily encrypted backup (pipe to age/gpg + immutable object storage with Object Lock)
TS=$(date -u +%Y%m%dT%H%M%SZ)
docker compose -f docker-compose.ha.yml exec -T postgres \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl -Fc \
  | gzip -9 > "/secure-backups/callhelper_${TS}.dump.gz"
sha256sum "/secure-backups/callhelper_${TS}.dump.gz" >> /secure-backups/SHA256SUMS
```

## 2. Verified Restore Procedure (Quarterly Drill Required)

```bash
createdb -h 127.0.0.1 -U "$POSTGRES_USER" callhelper_restore
gunzip -c /secure-backups/callhelper_<TS>.dump.gz \
  | pg_restore -U "$POSTGRES_USER" -d callhelper_restore --no-owner --no-acl --exit-on-error
# Verify row counts match SHA256SUMS / manifest across:
# subscribers, virtual_numbers, call_detail_records, call_sessions, call_legs,
# call_cel_events, path_transition_events, alembic_version.
```

## 3. Zero-Downtime SIP Derivation Key Rotation (`DEF-05`)

1. Set new `SIP_DERIVATION_KEY` and increment `SIP_KEY_VERSION` in secrets manager.
2. Run inside `control-api` container:
   ```bash
   docker compose -f docker-compose.ha.yml exec control-api python -m app.rotate_sip_keys --dry-run
   docker compose -f docker-compose.ha.yml exec control-api python -m app.rotate_sip_keys --apply
   ```
3. Clients automatically receive updated credentials on next `/api/v1/auth/sip-credentials` refresh.

## 4. Incident Rollback

- **Control API regression:** Roll back image tag, verify `/health` `200`, confirm startup stale-`ROUTED` reaper cleans orphaned CDRs, confirm `/api/v1/continuity/status` returns `"connected": true`.
- **ARI Stasis emergency bypass:** Set `ARI_CONTINUITY_ENABLED=false` and restart `control-api` — Asterisk `extensions.conf` automatically falls back to direct `Dial()` with zero dialplan edit required.
- **Database migration rollback:** `alembic downgrade -1` (verify against staging copy first).

## 5. Pre-CERT-In VAPT Security Checklist

- [ ] `CONTROL_API_ENABLE_DOCS=false` confirmed on public domain (`404` on `/docs`, `/openapi.json`).
- [ ] Asterisk `:8088` and `:8089` have **zero** public host port bindings.
- [ ] Caddy blocks `/api/v1/route/resolve`, `/api/v1/cdrs/complete`, `/api/v1/continuity/*`, `/api/v1/push/*` (`404`).
- [ ] Coturn SSRF rules deny loopback, link-local metadata (`169.254.0.0/16`), and private Docker/LAN peer ranges.
- [ ] `kamailio` `pike` + host `fail2ban` active on native Linux IPs (monitoring Asterisk `security.log`).
- [ ] `pip-audit` & `npm audit --omit=dev` show **0 Critical/High CVEs**.
- [ ] Written legal opinion / DoT Sandbox `G.S.R. 905(E)` order executed before enabling `TRUNK_MODE=real_sip`.
