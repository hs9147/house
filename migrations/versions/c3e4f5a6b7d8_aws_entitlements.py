"""aws_entitlements (사람별 AWS(Bedrock) 자격 확인 결과 — docs/llm-per-user-sso.md P0)

토큰은 저장하지 않는다 — 확인 결과와 AWS 쪽 사용자 이름만.

Revision ID: c3e4f5a6b7d8
Revises: b2d3e4f5a6c7
Create Date: 2026-12-04 00:00:00.000000
"""
import sqlalchemy as sa
from alembic import op

revision = 'c3e4f5a6b7d8'
down_revision = 'b2d3e4f5a6c7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'aws_entitlements',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('profile', sa.String(length=128), nullable=False),
        sa.Column('account_id', sa.String(length=32), nullable=False, server_default=''),
        sa.Column('role_name', sa.String(length=128), nullable=False, server_default=''),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='error'),
        sa.Column('aws_user', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('detail', sa.String(length=500), nullable=False, server_default=''),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email', 'profile', name='uq_aws_entitlement_email_profile'),
    )
    op.create_index('ix_aws_entitlements_email', 'aws_entitlements', ['email'])


def downgrade() -> None:
    op.drop_index('ix_aws_entitlements_email', table_name='aws_entitlements')
    op.drop_table('aws_entitlements')
