"""customer profiles: default weight, same-day pickup with a cutoff time

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('customer_profiles', sa.Column('default_weight_lbs', sa.Integer(), nullable=True))
    op.add_column('customer_profiles', sa.Column('same_day_pickup', sa.Boolean(), nullable=False,
                                                 server_default=sa.text('false')))
    op.add_column('customer_profiles', sa.Column('pickup_cutoff', sa.String(5), nullable=True))


def downgrade():
    op.drop_column('customer_profiles', 'pickup_cutoff')
    op.drop_column('customer_profiles', 'same_day_pickup')
    op.drop_column('customer_profiles', 'default_weight_lbs')
