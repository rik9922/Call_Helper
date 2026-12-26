-- Call_Helper Phase 15 — Device Push Tokens for Free Firebase Spark FCM Wake-Up
-- Preserves 100% offline/LAN operation when PUSH_PROVIDER=disabled.

CREATE TABLE IF NOT EXISTS device_push_tokens (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account      TEXT NOT NULL REFERENCES subscribers (account_code) ON DELETE CASCADE,
    device_id    TEXT NOT NULL CHECK (length(trim(device_id)) > 0),
    platform     TEXT NOT NULL DEFAULT 'android' CHECK (platform IN ('android')),
    fcm_token    TEXT NOT NULL CHECK (length(trim(fcm_token)) >= 16),
    app_version  TEXT NOT NULL DEFAULT 'unknown',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    active       BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_device_push_account_device UNIQUE (account, device_id)
);

CREATE INDEX IF NOT EXISTS idx_device_push_tokens_active_account
    ON device_push_tokens (account, updated_at DESC)
    WHERE active = TRUE;
