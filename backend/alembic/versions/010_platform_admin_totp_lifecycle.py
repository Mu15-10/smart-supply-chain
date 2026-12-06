"""Allow platform-admin TOTP revocation for the 1-d-c lifecycle."""

import sqlalchemy as sa

from alembic import op

revision = "010_totp_lifecycle"
down_revision = "009_outbox_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "platform_admins",
        "totp_secret_ciphertext",
        existing_type=sa.String(length=512),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "platform_admins",
        "totp_secret_ciphertext",
        existing_type=sa.String(length=512),
        nullable=False,
    )
