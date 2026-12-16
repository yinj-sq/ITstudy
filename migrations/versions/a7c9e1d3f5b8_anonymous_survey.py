"""问卷真匿名：答卷 student_id 可空 + 参与回执表（v28）。

匿名问卷不再在答卷表保存学生 id：参与资格单独记入 survey_receipt（只含
问卷、学生与提交时间，与答卷内容无关联字段），用于防止重复提交。
"""
from alembic import op
import sqlalchemy as sa

revision = 'a7c9e1d3f5b8'
down_revision = 'f1a4b6c8d0e3'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table):
    try:
        return {c['name']: c for c in sa.inspect(op.get_bind()).get_columns(table)}
    except Exception:
        return {}


def upgrade():
    cols = _columns('survey_answer')
    if cols and cols.get('student_id') is not None \
            and not cols['student_id'].get('nullable', True):
        op.alter_column('survey_answer', 'student_id',
                        existing_type=sa.Integer(), nullable=True)
    if 'survey_receipt' not in _tables():
        op.create_table(
            'survey_receipt',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('survey_id', sa.Integer(),
                      sa.ForeignKey('survey.id', ondelete='CASCADE'),
                      nullable=False),
            sa.Column('student_id', sa.Integer(),
                      sa.ForeignKey('student.id'), nullable=False),
            sa.Column('submitted_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('survey_id', 'student_id',
                                name='uq_survey_receipt_survey_student'),
        )
        op.create_index('ix_survey_receipt_survey_id',
                        'survey_receipt', ['survey_id'])
        op.create_index('ix_survey_receipt_student_id',
                        'survey_receipt', ['student_id'])
        op.create_index('ix_survey_receipt_submitted_at',
                        'survey_receipt', ['submitted_at'])


def downgrade():
    if 'survey_receipt' in _tables():
        op.drop_table('survey_receipt')
    cols = _columns('survey_answer')
    if cols.get('student_id') is not None and cols['student_id'].get('nullable'):
        op.alter_column('survey_answer', 'student_id',
                        existing_type=sa.Integer(), nullable=False)
