"""loads.archived_at: loads removed by the end-of-day clear (and older ignored/duplicate loads) are hidden from the
Loads list but kept, so search still finds them.

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('loads', sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column('loads', 'archived_at')
