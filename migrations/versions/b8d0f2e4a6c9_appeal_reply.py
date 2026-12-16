"""学生申诉回复字段（v29）：reply / replied_by / replied_at。"""
from alembic import op
import sqlalchemy as sa

revision = 'b8d0f2e4a6c9'
down_revision = 'a7c9e1d3f5b8'
branch_labels = None
depends_on = None


def _columns(table):
    try:
        return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}
    except Exception:
        return set()


def upgrade():
    cols = _columns('appeal')
    if not cols:
        return
    if 'reply' not in cols:
        op.add_column('appeal', sa.Column('reply', sa.Text(), nullable=True))
    if 'replied_by' not in cols:
        op.add_column('appeal', sa.Column('replied_by', sa.String(length=80),
                                          nullable=True))
    if 'replied_at' not in cols:
        op.add_column('appeal', sa.Column('replied_at', sa.DateTime(),
                                          nullable=True))


def downgrade():
    cols = _columns('appeal')
    for name in ('replied_at', 'replied_by', 'reply'):
        if name in cols:
            op.drop_column('appeal', name)
