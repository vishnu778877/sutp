"""same-day pickup moved from customer profiles into Posting Policy rules

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_column('customer_profiles', 'same_day_pickup')


def downgrade():
    op.add_column('customer_profiles', sa.Column('same_day_pickup', sa.Boolean(), nullable=True))
