"""Gate 7: Add path_transition_events table for Adaptive Path-Selection FSM audit logging.

Revision ID: 0005_gate7_path_transitions
Revises: 0004_gate5_outbound_proxy
Create Date: 2026-12-27
"""

from alembic import op

revision = "0005_gate7_path_transitions"
down_revision = "0004_gate5_outbound_proxy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS path_transition_events (
            id BIGSERIAL PRIMARY KEY,
            call_session_id VARCHAR(64) NOT NULL,
            account_code VARCHAR(64) NOT NULL,
            from_path VARCHAR(32) NOT NULL,
            to_path VARCHAR(32) NOT NULL,
            fsm_state VARCHAR(32) NOT NULL,
            trigger_metric VARCHAR(160) NOT NULL,
            score_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
            transition_ms INTEGER NOT NULL DEFAULT 0,
            outcome VARCHAR(32) NOT NULL DEFAULT 'APPLIED',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_path_transitions_account_created
            ON path_transition_events (account_code, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_path_transitions_session
            ON path_transition_events (call_session_id, created_at ASC);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS path_transition_events;")
