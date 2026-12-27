-- Gate 5: Kamailio :8443 WSS fronting (rewrite_contact='no') & unified call_sessions / call_legs (idempotent)

ALTER TABLE ps_endpoints ALTER COLUMN rewrite_contact SET DEFAULT 'no';
UPDATE ps_endpoints SET rewrite_contact = 'no' WHERE rewrite_contact IS DISTINCT FROM 'no';

CREATE TABLE IF NOT EXISTS call_sessions (
    call_session_id VARCHAR(64) PRIMARY KEY,
    caller_account VARCHAR(64) NOT NULL,
    callee_account VARCHAR(64) NOT NULL,
    signaling_mode VARCHAR(24) NOT NULL DEFAULT 'json_wss',
    orig_public_ip INET,
    term_public_ip INET,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    answered_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    disposition VARCHAR(32) NOT NULL DEFAULT 'ROUTED'
);
CREATE INDEX IF NOT EXISTS idx_call_sessions_caller_started
    ON call_sessions (caller_account, started_at DESC);

CREATE TABLE IF NOT EXISTS call_legs (
    leg_id VARCHAR(64) PRIMARY KEY,
    call_session_id VARCHAR(64) NOT NULL REFERENCES call_sessions(call_session_id) ON DELETE CASCADE,
    leg_type VARCHAR(32) NOT NULL,
    channel_id VARCHAR(128),
    route_decision VARCHAR(40) NOT NULL,
    reserved_seconds INTEGER NOT NULL DEFAULT 0,
    billsec INTEGER NOT NULL DEFAULT 0,
    cost_inr NUMERIC(10,4) NOT NULL DEFAULT 0,
    disposition VARCHAR(32) NOT NULL DEFAULT 'ROUTED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_call_legs_session
    ON call_legs (call_session_id);

-- Route OPTIONS qualify and INVITE/in-dialog requests through Kamailio (172.28.0.20:5060)
ALTER TABLE ps_aors
    ADD COLUMN IF NOT EXISTS outbound_proxy VARCHAR(255) DEFAULT 'sip:172.28.0.20:5060^3Blr^3Bhide';
ALTER TABLE ps_aors
    ADD COLUMN IF NOT EXISTS remove_unavailable VARCHAR(5) DEFAULT 'yes';
UPDATE ps_aors
    SET outbound_proxy = 'sip:172.28.0.20:5060^3Blr^3Bhide',
        remove_unavailable = 'yes'
    WHERE outbound_proxy IS NULL OR outbound_proxy = '' OR outbound_proxy LIKE '%;%' OR outbound_proxy NOT LIKE '%^3Bhide%' OR remove_unavailable IS DISTINCT FROM 'yes';

ALTER TABLE ps_endpoints
    ADD COLUMN IF NOT EXISTS outbound_proxy VARCHAR(255) DEFAULT NULL;
UPDATE ps_endpoints
    SET outbound_proxy = NULL,
        transport = 'transport-udp'
    WHERE rewrite_contact = 'no';
