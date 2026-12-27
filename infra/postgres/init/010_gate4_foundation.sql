-- Gate 4 Foundation (idempotent mirror of Alembic revision 0002_gate4_foundation)

CREATE TABLE IF NOT EXISTS devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id UUID NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
    device_key VARCHAR(128) NOT NULL,
    ed25519_pubkey_b64 TEXT,
    device_label VARCHAR(120),
    platform VARCHAR(32) NOT NULL DEFAULT 'android',
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (subscriber_id, device_key)
);
CREATE INDEX IF NOT EXISTS idx_devices_subscriber ON devices (subscriber_id) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscriber_id UUID NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
    device_key VARCHAR(128) NOT NULL DEFAULT 'default',
    token_hash CHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_refresh_tokens_sub ON refresh_tokens (subscriber_id) WHERE revoked_at IS NULL;

ALTER TABLE call_detail_records
    ADD COLUMN IF NOT EXISTS orig_public_ip VARCHAR(64),
    ADD COLUMN IF NOT EXISTS term_public_ip VARCHAR(64);
