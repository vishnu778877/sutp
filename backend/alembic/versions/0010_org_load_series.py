"""organizations.load_series: each organization's own Truckstop load number series (1xxx, 2xxx, ...).

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("organizations", sa.Column("load_series", sa.Integer(), nullable=True))
    op.create_unique_constraint("uq_organizations_load_series", "organizations", ["load_series"])


def downgrade():
    op.drop_constraint("uq_organizations_load_series", "organizations", type_="unique")
    op.drop_column("organizations", "load_series")
