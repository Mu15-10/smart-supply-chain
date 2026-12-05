"""Add durable delivery state to transactional email outbox."""

import sqlalchemy as sa

from alembic import op

revision = "009_outbox_delivery"
down_revision = "008_invite_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("outbox_events", sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"))
    op.add_column("outbox_events", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("outbox_events", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("outbox_events", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column("outbox_events", sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE outbox_events SET next_attempt_at = created_at WHERE next_attempt_at IS NULL")
    op.alter_column("outbox_events", "next_attempt_at", nullable=False)
    op.create_index("ix_outbox_events_delivery_claim", "outbox_events", ["status", "next_attempt_at", "locked_until"])


def downgrade() -> None:
    op.drop_index("ix_outbox_events_delivery_claim", table_name="outbox_events")
    op.drop_column("outbox_events", "locked_until")
    op.drop_column("outbox_events", "last_error")
    op.drop_column("outbox_events", "next_attempt_at")
    op.drop_column("outbox_events", "attempts")
    op.drop_column("outbox_events", "status")
