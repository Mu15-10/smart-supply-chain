"""Allow reuse of expired or consumed platform invitation codes."""

from alembic import op

revision = "008_invite_lifecycle"
down_revision = "007_platform_totp_replay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("uq_platform_tenant_invitation_code", "platform_tenant_invitations", type_="unique")


def downgrade() -> None:
    op.create_unique_constraint(
        "uq_platform_tenant_invitation_code", "platform_tenant_invitations", ["tenant_code"]
    )
