"""backup (fallback) AI provider per organization

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('llm_configurations', sa.Column('is_fallback', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index('uq_llm_fallback', 'llm_configurations', ['org_id'], unique=True, postgresql_where=sa.text('is_fallback'))


def downgrade():
    op.drop_index('uq_llm_fallback', table_name='llm_configurations')
    op.drop_column('llm_configurations', 'is_fallback')
