"""Add account activation and access-token versioning."""

import sqlalchemy as sa

from alembic import op

revision = "003_auth_versioning"
down_revision = "002_refresh_tokens"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    # Batch mode keeps the migration portable to SQLite, whose ALTER TABLE cannot
    # drop a column default directly. PostgreSQL still emits the native ALTER.
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column("token_version", server_default=None)
        batch_op.alter_column("is_active", server_default=None)


def downgrade():
    op.drop_column("users", "is_active")
    op.drop_column("users", "token_version")
