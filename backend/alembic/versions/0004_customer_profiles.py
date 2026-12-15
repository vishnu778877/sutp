"""customer master data (customer profiles) and the load -> customer link

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'customer_profiles',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('org_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('sender_emails', postgresql.JSONB(), nullable=False, server_default='[]'),
        sa.Column('email_domains', postgresql.JSONB(), nullable=False, server_default='[]'),
        sa.Column('aliases', postgresql.JSONB(), nullable=False, server_default='[]'),
        sa.Column('default_equipment_type', sa.String(200), nullable=True),
        sa.Column('default_equipment_requirements', sa.Text(), nullable=True),
        sa.Column('default_commodity', sa.String(200), nullable=True),
        sa.Column('same_day_pickup', sa.Boolean(), nullable=True),
        sa.Column('operational_instructions', sa.Text(), nullable=True),
        sa.Column('carrier_notes', sa.Text(), nullable=True),
        sa.Column('updated_by', sa.String(320), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('org_id', 'name'),
    )
    op.create_index('ix_customer_profiles_org_id', 'customer_profiles', ['org_id'])
    op.add_column('loads', sa.Column('customer_profile_id', postgresql.UUID(as_uuid=True),
                                     sa.ForeignKey('customer_profiles.id', ondelete='SET NULL'), nullable=True))


def downgrade():
    op.drop_column('loads', 'customer_profile_id')
    op.drop_index('ix_customer_profiles_org_id', table_name='customer_profiles')
    op.drop_table('customer_profiles')
