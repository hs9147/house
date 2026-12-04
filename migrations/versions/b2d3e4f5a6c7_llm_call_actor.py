"""llm_calls.actor (호출별 요청자 — 사람 이메일·앱 키·작업을 맡긴 사람)

Bedrock은 승인자 한 사람의 자격증명으로 서명해 CloudTrail에는 모든 호출이 그 사람으로 남는다. 호출별 사용자는
플랫폼이 기록한다(docs/llm-per-user-sso.md P1).

Revision ID: b2d3e4f5a6c7
Revises: a1c2e3f4b5d6
Create Date: 2026-12-04 00:00:00.000000
"""
import sqlalchemy as sa
from alembic import op

revision = 'b2d3e4f5a6c7'
down_revision = 'a1c2e3f4b5d6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # llm_calls는 리비전 없이 앱이 만들어 온 표다(create_all) — 없으면 리비전을 다 돈 뒤 따라잡기(env._catch_up)가
    # 이 열까지 갖춘 표를 만든다(c28d9e0f1a2b와 같은 방식).
    if not sa.inspect(op.get_bind()).has_table('llm_calls'):
        return
    op.add_column('llm_calls', sa.Column('actor', sa.String(length=255), nullable=False, server_default=''))
    op.create_index('ix_llm_calls_actor', 'llm_calls', ['actor'])


def downgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('llm_calls'):
        return
    op.drop_index('ix_llm_calls_actor', table_name='llm_calls')
    with op.batch_alter_table('llm_calls') as batch:
        batch.drop_column('actor')
