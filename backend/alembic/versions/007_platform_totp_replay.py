"""Add TOTP replay state to platform administrators."""

import sqlalchemy as sa

from alembic import op

revision = "007_platform_totp_replay"
down_revision = "006_platform_admin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("platform_admins", sa.Column("last_used_totp_step", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("platform_admins", "last_used_totp_step")
