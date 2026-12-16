"""教师/管理员初始密码修改标记（v31）。"""
from alembic import op
import sqlalchemy as sa

revision = 'd1f3b5c7e9a2'
down_revision = 'c9e1f3a5b7d2'
branch_labels = None
depends_on = None


def _columns(table):
    try:
        return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}
    except Exception:
        return set()


def upgrade():
    for table in ('admin_account', 'teacher'):
        cols = _columns(table)
        if cols and 'has_changed_password' not in cols:
            op.add_column(table, sa.Column(
                'has_changed_password', sa.Boolean(), nullable=False,
                server_default=sa.true()))


def downgrade():
    for table in ('admin_account', 'teacher'):
        cols = _columns(table)
        if 'has_changed_password' in cols:
            op.drop_column(table, 'has_changed_password')
