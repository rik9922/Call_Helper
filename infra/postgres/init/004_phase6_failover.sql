-- Call_Helper Phase 6 Migration: Seamless Automatic IP-to-SIM Failover
-- Idempotent: safe to re-run against an existing PostgreSQL database.

-- 1. Add optional carrier fallback PSTN/SIM number per subscriber
ALTER TABLE subscribers
    ADD COLUMN IF NOT EXISTS fallback_pstn_number VARCHAR(32);

-- Seed subscriber 1002 with simulated carrier number +919999000002 (auto-answer Milliwatt tone)
UPDATE subscribers
SET fallback_pstn_number = '+919999000002'
WHERE account_code = '1002'
  AND (fallback_pstn_number IS NULL OR fallback_pstn_number = '');

-- 2. Extend call_detail_records for failover observability
ALTER TABLE call_detail_records
    ADD COLUMN IF NOT EXISTS attempted_route TEXT,
    ADD COLUMN IF NOT EXISTS final_route TEXT,
    ADD COLUMN IF NOT EXISTS failover_reason TEXT,
    ADD COLUMN IF NOT EXISTS failover_ms INTEGER;

-- Allow ROUTE_FAILOVER_CARRIER in route_decision / attempted_route / final_route constraints
ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_route_decision_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_route_decision_check
    CHECK (route_decision IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER'));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_attempted_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_attempted_route_check
    CHECK (attempted_route IS NULL OR attempted_route IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER'));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_final_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_final_route_check
    CHECK (final_route IS NULL OR final_route IN ('ROUTE_FREE_IP', 'ROUTE_MOCK_CARRIER', 'ROUTE_FAILOVER_CARRIER'));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_failover_ms_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_failover_ms_check
    CHECK (failover_ms IS NULL OR failover_ms >= 0);

-- Backfill existing historical rows so attempted_route/final_route are never NULL
UPDATE call_detail_records
SET attempted_route = COALESCE(attempted_route, route_decision),
    final_route = COALESCE(final_route, route_decision)
WHERE attempted_route IS NULL OR final_route IS NULL;

CREATE INDEX IF NOT EXISTS idx_call_detail_records_final_route
    ON call_detail_records (final_route);
