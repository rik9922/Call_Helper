-- Call_Helper Phase 1 PostgreSQL 16 schema
-- Stores SIM-less subscribers, multi-number virtual pools, mock carrier DIDs, and CDRs.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Subscribers (SIM-less identities; zero SMS OTP dependency)
CREATE TABLE IF NOT EXISTS subscribers (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    account_code      TEXT NOT NULL UNIQUE,
    display_name      TEXT NOT NULL,
    email             TEXT UNIQUE,
    sip_username      TEXT NOT NULL UNIQUE,
    sip_realm         TEXT NOT NULL DEFAULT 'callhelper.local',
    -- Placeholder / digest marker only; actual local lab secrets live in infra/.env
    auth_method       TEXT NOT NULL DEFAULT 'dev_digest'
                      CHECK (auth_method IN ('passkey', 'ed25519', 'magic_link', 'dev_digest')),
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Virtual number pool (supports multiple virtual numbers / Caller IDs per subscriber)
CREATE TABLE IF NOT EXISTS virtual_numbers (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id     UUID REFERENCES subscribers (id) ON DELETE SET NULL,
    number_e164       TEXT NOT NULL UNIQUE,
    number_type       TEXT NOT NULL
                      CHECK (number_type IN ('internal_ip', 'virtual_did', 'mock_carrier')),
    label             TEXT NOT NULL DEFAULT 'default',
    is_default_cli    BOOLEAN NOT NULL DEFAULT FALSE,
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_virtual_numbers_subscriber_id
    ON virtual_numbers (subscriber_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_virtual_numbers_one_default_cli
    ON virtual_numbers (subscriber_id)
    WHERE is_default_cli = TRUE AND subscriber_id IS NOT NULL;

-- 3. Mock Indian carrier pool (+919999000001 .. +919999000005)
CREATE TABLE IF NOT EXISTS mock_carrier_numbers (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    number_e164       TEXT NOT NULL UNIQUE,
    endpoint_behavior TEXT NOT NULL
                      CHECK (endpoint_behavior IN ('echo', 'tone_1000hz', 'tone_440hz', 'busy', 'ring_echo')),
    description       TEXT NOT NULL,
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Call Detail Records (CDRs)
CREATE TABLE IF NOT EXISTS cdrs (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    call_id           TEXT NOT NULL,
    caller_account    TEXT,
    caller_cli        TEXT NOT NULL,
    callee_number     TEXT NOT NULL,
    route_path        TEXT NOT NULL
                      CHECK (route_path IN ('ip_local_free', 'hybrid_carrier_trunk', 'echo_test', 'tone_test', 'unknown')),
    trunk_name        TEXT,
    sip_status_code   INTEGER,
    disposition       TEXT NOT NULL DEFAULT 'FAILED'
                      CHECK (disposition IN ('ANSWERED', 'NO_ANSWER', 'BUSY', 'FAILED')),
    media_codec       TEXT,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    answered_at       TIMESTAMPTZ,
    ended_at          TIMESTAMPTZ,
    duration_sec      INTEGER NOT NULL DEFAULT 0 CHECK (duration_sec >= 0),
    billsec           INTEGER NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_cdrs_started_at ON cdrs (started_at DESC);
CREATE INDEX IF NOT EXISTS idx_cdrs_call_id ON cdrs (call_id);
CREATE INDEX IF NOT EXISTS idx_cdrs_caller_account ON cdrs (caller_account);

-- Seed 3 SIM-less test accounts (1001, 1002, 1003)
INSERT INTO subscribers (account_code, display_name, email, sip_username, auth_method)
VALUES
    ('1001', 'Lab User 1001', '1001@callhelper.local', '1001', 'dev_digest'),
    ('1002', 'Lab User 1002', '1002@callhelper.local', '1002', 'dev_digest'),
    ('1003', 'Lab User 1003', '1003@callhelper.local', '1003', 'dev_digest')
ON CONFLICT (account_code) DO NOTHING;

-- Seed virtual numbers (internal IP numbers + multiple virtual Caller IDs for 1001)
INSERT INTO virtual_numbers (subscriber_id, number_e164, number_type, label, is_default_cli)
SELECT id, '1001', 'internal_ip', 'Internal IP', FALSE FROM subscribers WHERE account_code = '1001'
UNION ALL
SELECT id, '+918000001001', 'virtual_did', 'Primary Virtual CLI', TRUE FROM subscribers WHERE account_code = '1001'
UNION ALL
SELECT id, '+918000001011', 'virtual_did', 'Secondary Business CLI', FALSE FROM subscribers WHERE account_code = '1001'
UNION ALL
SELECT id, '1002', 'internal_ip', 'Internal IP', FALSE FROM subscribers WHERE account_code = '1002'
UNION ALL
SELECT id, '+918000001002', 'virtual_did', 'Primary Virtual CLI', TRUE FROM subscribers WHERE account_code = '1002'
UNION ALL
SELECT id, '1003', 'internal_ip', 'Internal IP', FALSE FROM subscribers WHERE account_code = '1003'
UNION ALL
SELECT id, '+918000001003', 'virtual_did', 'Primary Virtual CLI', TRUE FROM subscribers WHERE account_code = '1003'
ON CONFLICT (number_e164) DO NOTHING;

-- Seed 5 simulated Indian mobile numbers on asterisk-mock-carrier
INSERT INTO mock_carrier_numbers (number_e164, endpoint_behavior, description)
VALUES
    ('+919999000001', 'echo', 'Simulated Airtel/Jio mobile #1 - Auto-answer echo test'),
    ('+919999000002', 'tone_1000hz', 'Simulated mobile #2 - Auto-answer 1000Hz milliwatt tone'),
    ('+919999000003', 'tone_440hz', 'Simulated mobile #3 - Auto-answer 440Hz tone'),
    ('+919999000004', 'busy', 'Simulated mobile #4 - Returns 486 Busy Here'),
    ('+919999000005', 'ring_echo', 'Simulated mobile #5 - Rings 2s then answers with echo')
ON CONFLICT (number_e164) DO NOTHING;
