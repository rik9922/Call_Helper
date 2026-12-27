"""Gate 9 compliance prep: subscriber DPDP consents table.

Revision ID: 0007_gate9_compliance_prep
Revises: 0006_gate8_ari_continuity
Create Date: 2026-12-27
"""

from alembic import op

revision = "0007_gate9_compliance_prep"
down_revision = "0006_gate8_ari_continuity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subscriber_consents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            subscriber_id UUID NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
            policy_version VARCHAR(32) NOT NULL,
            consent_type VARCHAR(48) NOT NULL CHECK (
                consent_type IN (
                    'dpdp_data_processing',
                    'emergency_112_disclosure',
                    'cdr_retention_notice'
                )
            ),
            granted BOOLEAN NOT NULL,
            ip_address VARCHAR(64),
            user_agent VARCHAR(255),
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_subscriber_consents_sub_time
            ON subscriber_consents (subscriber_id, recorded_at DESC);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_subscriber_consents_sub_time;
        DROP TABLE IF EXISTS subscriber_consents;
        """
    )
