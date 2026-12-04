"""Add platform administrators, TOTP recovery codes, and tenant invitations."""

import sqlalchemy as sa

from alembic import op

revision = "006_platform_admin"
down_revision = "005_email_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_admins",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("totp_secret_ciphertext", sa.String(length=512), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="uq_platform_admin_email"),
    )
    op.create_table(
        "platform_admin_recovery_codes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("platform_admin_id", sa.String(length=36), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["platform_admin_id"], ["platform_admins.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash", name="uq_platform_recovery_code_hash"),
    )
    op.create_index("ix_platform_recovery_admin", "platform_admin_recovery_codes", ["platform_admin_id"])
    op.create_table(
        "platform_tenant_invitations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("tenant_code", sa.String(length=80), nullable=False),
        sa.Column("tenant_name", sa.String(length=200), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_platform_tenant_invitation_hash"),
        sa.UniqueConstraint("tenant_code", name="uq_platform_tenant_invitation_code"),
    )


def downgrade() -> None:
    op.drop_table("platform_tenant_invitations")
    op.drop_index("ix_platform_recovery_admin", table_name="platform_admin_recovery_codes")
    op.drop_table("platform_admin_recovery_codes")
    op.drop_table("platform_admins")
