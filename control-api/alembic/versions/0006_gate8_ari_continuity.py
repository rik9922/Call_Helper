"""Gate 8 ARI continuity rescue: extend call_legs and add call_cel_events.

Revision ID: 0006_gate8_ari_continuity
Revises: 0005_gate7_path_transitions
Create Date: 2026-12-27
"""

from alembic import op

revision = "0006_gate8_ari_continuity"
down_revision = "0005_gate7_path_transitions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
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
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS call_cel_events;
        ALTER TABLE call_legs
            DROP COLUMN IF EXISTS metadata,
            DROP COLUMN IF EXISTS hangup_cause,
            DROP COLUMN IF EXISTS ended_at,
            DROP COLUMN IF EXISTS answered_at,
            DROP COLUMN IF EXISTS started_at;
        """
    )
