"""truckstop_posted_loads.environment: which Truckstop environment a posting lives in (all earlier ones: integration)

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('truckstop_posted_loads', sa.Column('environment', sa.String(20), nullable=True))
    op.execute("UPDATE truckstop_posted_loads p SET environment = coalesce("
               "(SELECT CASE WHEN t.environment = 'mock' THEN 'mock' ELSE 'integration' END "
               " FROM truckstop_integrations t WHERE t.org_id = p.org_id), 'integration')")


def downgrade():
    op.drop_column('truckstop_posted_loads', 'environment')
