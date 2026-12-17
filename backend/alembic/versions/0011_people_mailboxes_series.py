"""One company, several people: each person's mailbox, number series and posting switch; "Log in as" sessions.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("organization_members", sa.Column("load_series", sa.Integer(), nullable=True))
    op.add_column("organization_members", sa.Column("load_seq", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("organization_members", sa.Column("auto_post", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_unique_constraint("uq_members_org_series", "organization_members", ["org_id", "load_series"])
    op.add_column("user_sessions", sa.Column("impersonated_by", UUID(as_uuid=True),
                                             sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True))
    op.add_column("connected_email_accounts", sa.Column("user_id", UUID(as_uuid=True),
                                                        sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_connected_email_accounts_user_id", "connected_email_accounts", ["user_id"])
    op.add_column("loads", sa.Column("owner_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"),
                                     nullable=True))
    op.add_column("loads", sa.Column("owner_seq", sa.Integer(), nullable=True))
    op.create_index("ix_loads_owner_user_id", "loads", ["owner_user_id"])


def downgrade():
    op.drop_index("ix_loads_owner_user_id", "loads")
    op.drop_column("loads", "owner_seq")
    op.drop_column("loads", "owner_user_id")
    op.drop_index("ix_connected_email_accounts_user_id", "connected_email_accounts")
    op.drop_column("connected_email_accounts", "user_id")
    op.drop_column("user_sessions", "impersonated_by")
    op.drop_constraint("uq_members_org_series", "organization_members", type_="unique")
    op.drop_column("organization_members", "auto_post")
    op.drop_column("organization_members", "load_seq")
    op.drop_column("organization_members", "load_series")
