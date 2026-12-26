-- Call_Helper Phase 12 Migration: Asterisk 22 Realtime Schema Hardening & Zombie Channel Guards
-- Idempotent: safe to re-run against an existing PostgreSQL database.

-- 1. Fix Asterisk 22 ODBC error: column "contact" does not exist on ps_aors
ALTER TABLE ps_aors
    ADD COLUMN IF NOT EXISTS contact VARCHAR(255);

-- 2. Add missing Asterisk 22 column (`mailboxes`) and RTP/SIP session timers to prevent zombie calls
ALTER TABLE ps_endpoints
    ADD COLUMN IF NOT EXISTS mailboxes VARCHAR(40),
    ADD COLUMN IF NOT EXISTS rtp_timeout INTEGER DEFAULT 30,
    ADD COLUMN IF NOT EXISTS rtp_timeout_hold INTEGER DEFAULT 300,
    ADD COLUMN IF NOT EXISTS timers VARCHAR(10) DEFAULT 'yes',
    ADD COLUMN IF NOT EXISTS timers_min_se INTEGER DEFAULT 90,
    ADD COLUMN IF NOT EXISTS timers_sess_expires INTEGER DEFAULT 1800;

-- Backfill existing rows cleanly
UPDATE ps_endpoints
SET rtp_timeout = COALESCE(rtp_timeout, 30),
    rtp_timeout_hold = COALESCE(rtp_timeout_hold, 300),
    timers = COALESCE(timers, 'yes'),
    timers_min_se = COALESCE(timers_min_se, 90),
    timers_sess_expires = COALESCE(timers_sess_expires, 1800)
WHERE rtp_timeout IS NULL
   OR rtp_timeout_hold IS NULL
   OR timers IS NULL
   OR timers_min_se IS NULL
   OR timers_sess_expires IS NULL;

-- 3. Create ps_endpoint_id_ips so res_pjsip_endpoint_identifier_ip.so has full schema support
CREATE TABLE IF NOT EXISTS ps_endpoint_id_ips (
    id                      VARCHAR(64) PRIMARY KEY,
    endpoint                VARCHAR(64),
    match                   VARCHAR(80),
    srv_lookups             VARCHAR(5),
    match_header            VARCHAR(255)
);
