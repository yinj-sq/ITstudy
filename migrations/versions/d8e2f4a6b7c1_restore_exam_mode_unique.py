"""考试模式成绩唯一约束（v26，幂等）。

v25 为支持练习多次成绩删除了 uq_result_student_exam，考试模式失去数据库级
唯一兜底。本迁移给 result 增加 exam_mode 并按所属试卷回填，清理历史并发产生
的考试模式重复成绩（留存每人每卷最新一条），再建立仅约束 exam 模式的部分
唯一索引（与 app/models.py 的 migrate_db v26 逻辑一致）。
"""
from alembic import op
import sqlalchemy as sa

revision = 'd8e2f4a6b7c1'
down_revision = 'c7d9e1f3a5b2'
branch_labels = None
depends_on = None


def _columns(table):
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table):
    return {i['name'] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade():
    if 'exam_mode' not in _columns('result'):
        op.add_column('result', sa.Column(
            'exam_mode', sa.String(length=20), nullable=False,
            server_default='exam'))
    op.execute(
        "UPDATE result r SET exam_mode = COALESCE("
        "(SELECT e.exam_mode FROM exam e WHERE e.id = r.exam_id), 'exam') "
        "WHERE r.exam_mode IS DISTINCT FROM COALESCE("
        "(SELECT e.exam_mode FROM exam e WHERE e.id = r.exam_id), 'exam')")
    op.execute(
        "DELETE FROM result WHERE id IN ("
        " SELECT id FROM ("
        "  SELECT id, ROW_NUMBER() OVER ("
        "   PARTITION BY student_id, exam_id ORDER BY id DESC) AS rn"
        "  FROM result WHERE exam_mode = 'exam') d WHERE d.rn > 1)")
    if 'uq_result_student_exam_exam' not in _indexes('result'):
        op.execute(
            "CREATE UNIQUE INDEX uq_result_student_exam_exam "
            "ON result (student_id, exam_id) WHERE exam_mode = 'exam'")


def downgrade():
    op.execute("DROP INDEX IF EXISTS uq_result_student_exam_exam")
    if 'exam_mode' in _columns('result'):
        op.drop_column('result', 'exam_mode')
