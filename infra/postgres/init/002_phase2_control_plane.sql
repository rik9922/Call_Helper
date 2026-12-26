-- Call_Helper Phase 2 Migration: SIM-less Auth (Password + Ed25519),
-- Dynamic Number Pooling, Private ENUM Registry, and call_detail_records.
-- Idempotent: safe to re-run against an existing Phase 1 database.

-- 1. Extend subscribers for SIM-less password & Ed25519 keypair auth (zero SMS OTP)
ALTER TABLE subscribers
    ADD COLUMN IF NOT EXISTS password_hash TEXT,
    ADD COLUMN IF NOT EXISTS ed25519_public_key TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'subscribers_ed25519_public_key_key'
    ) THEN
        ALTER TABLE subscribers
            ADD CONSTRAINT subscribers_ed25519_public_key_key UNIQUE (ed25519_public_key);
    END IF;
END $$;

ALTER TABLE subscribers DROP CONSTRAINT IF EXISTS subscribers_auth_method_check;
ALTER TABLE subscribers
    ADD CONSTRAINT subscribers_auth_method_check
    CHECK (auth_method IN ('password', 'passkey', 'ed25519', 'magic_link', 'dev_digest'));

-- 2. Extend virtual_numbers for pool tracking (available / active / idle / reclaimed)
ALTER TABLE virtual_numbers
    ADD COLUMN IF NOT EXISTS pool_status TEXT NOT NULL DEFAULT 'active',
    ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ;

ALTER TABLE virtual_numbers DROP CONSTRAINT IF EXISTS virtual_numbers_pool_status_check;
ALTER TABLE virtual_numbers
    ADD CONSTRAINT virtual_numbers_pool_status_check
    CHECK (pool_status IN ('available', 'active', 'idle', 'reclaimed'));

CREATE INDEX IF NOT EXISTS idx_virtual_numbers_pool_status
    ON virtual_numbers (pool_status);

UPDATE virtual_numbers
SET claimed_at = COALESCE(claimed_at, created_at),
    last_used_at = COALESCE(last_used_at, created_at)
WHERE subscriber_id IS NOT NULL;

-- Pre-seed unclaimed virtual number pool entries
INSERT INTO virtual_numbers (subscriber_id, number_e164, number_type, label, is_default_cli, pool_status)
VALUES
    (NULL, '+918000000001', 'virtual_did', 'Pool DID #1', FALSE, 'available'),
    (NULL, '+918000000002', 'virtual_did', 'Pool DID #2', FALSE, 'available'),
    (NULL, '+918000000003', 'virtual_did', 'Pool DID #3', FALSE, 'available'),
    (NULL, '+918000000004', 'virtual_did', 'Pool DID #4', FALSE, 'available'),
    (NULL, '+918000000005', 'virtual_did', 'Pool DID #5', FALSE, 'available')
ON CONFLICT (number_e164) DO NOTHING;

-- 3. One-time Ed25519 challenge nonces
CREATE TABLE IF NOT EXISTS auth_challenges (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id   UUID NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    nonce           TEXT NOT NULL UNIQUE,
    expires_at      TIMESTAMPTZ NOT NULL,
    used_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_auth_challenges_subscriber_id
    ON auth_challenges (subscriber_id);

-- 4. Private ENUM / Peered IP Registry
CREATE TABLE IF NOT EXISTS private_enum_records (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    number_e164     TEXT NOT NULL UNIQUE,
    sip_uri         TEXT NOT NULL,
    owner_type      TEXT NOT NULL CHECK (owner_type IN ('local', 'peered_voip')),
    priority        INTEGER NOT NULL DEFAULT 10,
    is_reachable    BOOLEAN NOT NULL DEFAULT TRUE,
    description     TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_private_enum_reachable
    ON private_enum_records (number_e164)
    WHERE is_reachable = TRUE;

-- Seed local platform IP routes and simulated peered VoIP network numbers (₹0.00/min)
INSERT INTO private_enum_records (number_e164, sip_uri, owner_type, priority, is_reachable, description)
VALUES
    ('1001', 'sip:1001@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1001'),
    ('1002', 'sip:1002@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1002'),
    ('1003', 'sip:1003@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1003'),
    ('1001-sip', 'sip:1001-sip@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1001 (SIP)'),
    ('1002-sip', 'sip:1002-sip@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1002 (SIP)'),
    ('1003-sip', 'sip:1003-sip@callhelper.local', 'local', 10, TRUE, 'Local Lab Account 1003 (SIP)'),
    ('+918000001001', 'sip:1001@callhelper.local', 'local', 10, TRUE, 'Virtual DID -> 1001'),
    ('+918000001011', 'sip:1001@callhelper.local', 'local', 20, TRUE, 'Secondary Business DID -> 1001'),
    ('+918000001002', 'sip:1002@callhelper.local', 'local', 10, TRUE, 'Virtual DID -> 1002'),
    ('+918000001003', 'sip:1003@callhelper.local', 'local', 10, TRUE, 'Virtual DID -> 1003'),
    ('+919800000001', 'sip:peered-alice@peered-voip.local', 'peered_voip', 10, TRUE, 'Simulated peered VoIP user Alice'),
    ('+919800000002', 'sip:peered-bob@peered-voip.local', 'peered_voip', 10, TRUE, 'Simulated peered VoIP user Bob')
ON CONFLICT (number_e164) DO NOTHING;

-- 5. Phase 2 Call Detail Records (route decisions + simulated wholesale cost)
CREATE TABLE IF NOT EXISTS call_detail_records (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    call_id             TEXT NOT NULL,
    caller_account      TEXT,
    caller_cli          TEXT NOT NULL,
    callee_raw          TEXT NOT NULL,
    callee_normalized   TEXT NOT NULL,
    route_decision      TEXT NOT NULL
                        CHECK (route_decision IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER')),
    sip_target          TEXT NOT NULL,
    cost_per_min_inr    NUMERIC(10, 4) NOT NULL DEFAULT 0.0000 CHECK (cost_per_min_inr >= 0),
    estimated_cost_inr  NUMERIC(10, 4) NOT NULL DEFAULT 0.0000 CHECK (estimated_cost_inr >= 0),
    disposition         TEXT NOT NULL DEFAULT 'ROUTED'
                        CHECK (disposition IN ('ROUTED', 'ANSWERED', 'NO_ANSWER', 'BUSY', 'FAILED')),
    duration_sec        INTEGER NOT NULL DEFAULT 0 CHECK (duration_sec >= 0),
    billsec             INTEGER NOT NULL DEFAULT 0 CHECK (billsec >= 0),
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at            TIMESTAMPTZ,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_call_detail_records_started_at
    ON call_detail_records (started_at DESC);
CREATE INDEX IF NOT EXISTS idx_call_detail_records_call_id
    ON call_detail_records (call_id);
CREATE INDEX IF NOT EXISTS idx_call_detail_records_route_decision
    ON call_detail_records (route_decision);
