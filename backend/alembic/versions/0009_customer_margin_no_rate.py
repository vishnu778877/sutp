"""customer_profiles.margin_pct (carrier rate = customer rate minus this %, instead of the general rate rules) and
post_without_rate (bids / RFQs: the load is posted with no rate).

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('customer_profiles', sa.Column('margin_pct', sa.Float(), nullable=True))
    op.add_column('customer_profiles', sa.Column('post_without_rate', sa.Boolean(), nullable=False, server_default=sa.text('false')))


def downgrade():
    op.drop_column('customer_profiles', 'post_without_rate')
    op.drop_column('customer_profiles', 'margin_pct')
