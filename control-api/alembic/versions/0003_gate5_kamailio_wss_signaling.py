"""Gate 5: Kamailio :8443 WSS fronting (rewrite_contact='no') & unified call_sessions/call_legs.

Revision ID: 0003_gate5_kamailio_wss
Revises: 0002_gate4_foundation
Create Date: 2026-12-27
"""

from alembic import op

revision = "0003_gate5_kamailio_wss"
down_revision = "0002_gate4_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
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
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS call_legs;
        DROP TABLE IF EXISTS call_sessions;
        UPDATE ps_endpoints SET rewrite_contact = 'yes' WHERE rewrite_contact = 'no';
        ALTER TABLE ps_endpoints ALTER COLUMN rewrite_contact SET DEFAULT 'yes';
        """
    )
