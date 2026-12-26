-- Call_Helper Phase 7 Migration: Zero-Install 1-Tap WebRTC Guest Call Links
-- Idempotent: safe to re-run against an existing PostgreSQL database.

CREATE TABLE IF NOT EXISTS guest_call_links (
    token            TEXT PRIMARY KEY,
    creator_account  TEXT NOT NULL,
    caller_cli       TEXT NOT NULL,
    guest_sip_user   TEXT NOT NULL UNIQUE,
    status           TEXT NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING', 'ACTIVE', 'EXPIRED', 'COMPLETED')),
    call_id          TEXT,
    expires_at       TIMESTAMPTZ NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    answered_at      TIMESTAMPTZ,
    completed_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_guest_call_links_active_expiry
    ON guest_call_links (expires_at)
    WHERE status IN ('PENDING', 'ACTIVE');

CREATE INDEX IF NOT EXISTS idx_guest_call_links_creator
    ON guest_call_links (creator_account, created_at DESC);

-- Extend call_detail_records route constraints to include ROUTE_GUEST_WEB_IP
ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_route_decision_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_route_decision_check
    CHECK (route_decision IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER', 'ROUTE_GUEST_WEB_IP'));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_attempted_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_attempted_route_check
    CHECK (attempted_route IS NULL OR attempted_route IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER', 'ROUTE_GUEST_WEB_IP'));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_final_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_final_route_check
    CHECK (final_route IS NULL OR final_route IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER', 'ROUTE_GUEST_WEB_IP'));
