-- Call_Helper Phase 9 Migration: Pluggable Real PSTN Trunk & Guardrail Audit Logging
-- Idempotent: safe to re-run against an existing PostgreSQL database.

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_route_decision_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_route_decision_check
    CHECK (route_decision IN (
        'ROUTE_FREE_IP',
        'ROUTE_MOCK_CARRIER',
        'ROUTE_FAILOVER_CARRIER',
        'ROUTE_GUEST_WEB_IP',
        'ROUTE_REAL_PSTN',
        'ROUTE_BLOCKED_PSTN'
    ));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_attempted_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_attempted_route_check
    CHECK (attempted_route IS NULL OR attempted_route IN (
        'ROUTE_FREE_IP',
        'ROUTE_MOCK_CARRIER',
        'ROUTE_FAILOVER_CARRIER',
        'ROUTE_GUEST_WEB_IP',
        'ROUTE_REAL_PSTN',
        'ROUTE_BLOCKED_PSTN'
    ));

ALTER TABLE call_detail_records
    DROP CONSTRAINT IF EXISTS call_detail_records_final_route_check;

ALTER TABLE call_detail_records
    ADD CONSTRAINT call_detail_records_final_route_check
    CHECK (final_route IS NULL OR final_route IN (
        'ROUTE_FREE_IP',
        'ROUTE_MOCK_CARRIER',
        'ROUTE_FAILOVER_CARRIER',
        'ROUTE_GUEST_WEB_IP',
        'ROUTE_REAL_PSTN',
        'ROUTE_BLOCKED_PSTN'
    ));

CREATE INDEX IF NOT EXISTS idx_call_detail_records_real_pstn_day
    ON call_detail_records (started_at DESC)
    WHERE COALESCE(final_route, route_decision) = 'ROUTE_REAL_PSTN';
