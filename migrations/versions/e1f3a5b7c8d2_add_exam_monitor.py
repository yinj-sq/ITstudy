"""答题行为记录字段（v27）：result.monitor 与 exam_attempt.monitor（幂等）。"""
from alembic import op
import sqlalchemy as sa

revision = 'e1f3a5b7c8d2'
down_revision = 'd8e2f4a6b7c1'
branch_labels = None
depends_on = None


def _columns(table):
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade():
    if 'monitor' not in _columns('result'):
        op.add_column('result', sa.Column('monitor', sa.Text(), nullable=True))
    if 'monitor' not in _columns('exam_attempt'):
        op.add_column('exam_attempt', sa.Column(
            'monitor', sa.Text(), nullable=True))


def downgrade():
    if 'monitor' in _columns('exam_attempt'):
        op.drop_column('exam_attempt', 'monitor')
    if 'monitor' in _columns('result'):
        op.drop_column('result', 'monitor')
