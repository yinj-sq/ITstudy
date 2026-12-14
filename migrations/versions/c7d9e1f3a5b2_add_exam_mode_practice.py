"""考试/练习模式、全局收卷时间与练习多次成绩（v25，幂等）。"""
from alembic import op
import sqlalchemy as sa

revision = 'c7d9e1f3a5b2'
down_revision = 'a4f7c2d9e610'
branch_labels = None
depends_on = None


def _columns(table):
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade():
    cols = _columns('exam')
    if 'exam_mode' not in cols:
        op.add_column('exam', sa.Column(
            'exam_mode', sa.String(length=20), nullable=False,
            server_default='exam'))
    if 'collected_at' not in cols:
        op.add_column('exam', sa.Column(
            'collected_at', sa.DateTime(), nullable=True))
    op.execute(
        "ALTER TABLE result DROP CONSTRAINT IF EXISTS "
        "uq_result_student_exam")
    op.execute(
        "UPDATE exam SET collected_at = NOW() "
        "WHERE is_collected = TRUE AND collected_at IS NULL")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_exam_exam_mode ON exam (exam_mode)")


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_exam_exam_mode")
    op.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM result GROUP BY student_id, exam_id "
        "HAVING COUNT(*) > 1) THEN "
        "ALTER TABLE result ADD CONSTRAINT uq_result_student_exam "
        "UNIQUE (student_id, exam_id); "
        "END IF; END $$")
    cols = _columns('exam')
    if 'collected_at' in cols:
        op.drop_column('exam', 'collected_at')
    if 'exam_mode' in cols:
        op.drop_column('exam', 'exam_mode')
