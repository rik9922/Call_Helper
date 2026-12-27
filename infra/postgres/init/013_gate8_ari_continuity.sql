-- Gate 8: Active-Call Continuity Rescue (ARI Stasis split-leg accounting & CEL audit log)

ALTER TABLE call_legs
    ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS ended_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS hangup_cause INTEGER,
    ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE IF NOT EXISTS call_cel_events (
    id BIGSERIAL PRIMARY KEY,
    call_session_id VARCHAR(64) NOT NULL,
    event_type VARCHAR(48) NOT NULL,
    channel_id VARCHAR(128),
    bridge_id VARCHAR(128),
    cause INTEGER,
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_call_cel_events_session ON call_cel_events (call_session_id, id);
