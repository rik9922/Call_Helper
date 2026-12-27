"""Gate 5: Add outbound_proxy to ps_aors & ps_endpoints so Asterisk 22 routes OPTIONS & INVITE via Kamailio.

Revision ID: 0004_gate5_outbound_proxy
Revises: 0003_gate5_kamailio_wss
Create Date: 2026-12-27
"""

from alembic import op

revision = "0004_gate5_outbound_proxy"
down_revision = "0003_gate5_kamailio_wss"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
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
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE ps_endpoints DROP COLUMN IF EXISTS outbound_proxy;
        ALTER TABLE ps_aors DROP COLUMN IF EXISTS remove_unavailable;
        ALTER TABLE ps_aors DROP COLUMN IF EXISTS outbound_proxy;
        """
    )
