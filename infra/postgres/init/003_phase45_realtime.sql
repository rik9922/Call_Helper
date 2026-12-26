-- Call_Helper Phase 4.5 Migration:
--   1. Drop unused Phase 1 `cdrs` table (replaced by `call_detail_records`).
--   2. Create Asterisk 22 PJSIP Realtime tables (ps_endpoints, ps_auths, ps_aors)
--      so newly registered SIM-less users (1004+) are live with zero Asterisk restart.
-- Idempotent: safe to re-run.

DROP TABLE IF EXISTS cdrs;

-- Asterisk PJSIP Realtime: ps_aors
CREATE TABLE IF NOT EXISTS ps_aors (
    id                      VARCHAR(64) PRIMARY KEY,
    max_contacts            INTEGER DEFAULT 5,
    remove_existing         VARCHAR(5) DEFAULT 'yes',
    qualify_frequency       INTEGER DEFAULT 30,
    support_path            VARCHAR(5) DEFAULT 'yes'
);

-- Asterisk PJSIP Realtime: ps_auths
-- NOTE: Local ₹0 dev uses auth_type='userpass'. Production should use ephemeral signed credentials.
CREATE TABLE IF NOT EXISTS ps_auths (
    id                      VARCHAR(64) PRIMARY KEY,
    auth_type               VARCHAR(16) NOT NULL DEFAULT 'userpass',
    password                VARCHAR(128),
    username                VARCHAR(64) NOT NULL,
    realm                   VARCHAR(128) DEFAULT 'callhelper.local'
);

-- Asterisk PJSIP Realtime: ps_endpoints
CREATE TABLE IF NOT EXISTS ps_endpoints (
    id                      VARCHAR(64) PRIMARY KEY,
    transport               VARCHAR(64),
    aors                    VARCHAR(200),
    auth                    VARCHAR(100),
    context                 VARCHAR(64) DEFAULT 'from-internal',
    disallow                VARCHAR(200) DEFAULT 'all',
    allow                   VARCHAR(200) DEFAULT 'opus,ulaw,alaw',
    direct_media            VARCHAR(5) DEFAULT 'no',
    rtp_symmetric           VARCHAR(5) DEFAULT 'yes',
    force_rport             VARCHAR(5) DEFAULT 'yes',
    rewrite_contact         VARCHAR(5) DEFAULT 'yes',
    webrtc                  VARCHAR(5) DEFAULT 'yes',
    dtls_auto_generate_cert VARCHAR(5) DEFAULT 'yes',
    trust_id_inbound        VARCHAR(5) DEFAULT 'yes',
    send_pai                VARCHAR(5) DEFAULT 'yes',
    callerid                VARCHAR(128),
    max_audio_streams       INTEGER DEFAULT 1,
    max_video_streams       INTEGER DEFAULT 0
);
