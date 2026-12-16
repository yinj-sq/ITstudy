"""答题行为采集、题目解析复核队列与题篮表（v34）。"""
from alembic import op
import sqlalchemy as sa

revision = 'a5c7e9f1b3d6'
down_revision = 'f6b8d0c2e4a7'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    tables = _tables()
    if 'answer_behavior' not in tables:
        op.create_table(
            'answer_behavior',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('student_id', sa.Integer(),
                      sa.ForeignKey('student.id'), nullable=False),
            sa.Column('exam_id', sa.Integer(),
                      sa.ForeignKey('exam.id'), nullable=False),
            sa.Column('question_id', sa.Integer(),
                      sa.ForeignKey('question.id'), nullable=False),
            sa.Column('elapsed_ms', sa.Integer(), nullable=True),
            sa.Column('modify_count', sa.Integer(), nullable=True),
            sa.Column('confidence', sa.Integer(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('student_id', 'exam_id', 'question_id',
                                name='uq_answer_behavior_student_exam_q'),
        )
        op.create_index('ix_answer_behavior_student_id',
                        'answer_behavior', ['student_id'])
        op.create_index('ix_answer_behavior_exam_id',
                        'answer_behavior', ['exam_id'])
        op.create_index('ix_answer_behavior_question_id',
                        'answer_behavior', ['question_id'])
        op.create_index('ix_answer_behavior_exam_student',
                        'answer_behavior', ['exam_id', 'student_id'])
    if 'question_analysis_review' not in tables:
        op.create_table(
            'question_analysis_review',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('question_id', sa.Integer(),
                      sa.ForeignKey('question.id'), nullable=False),
            sa.Column('proposed_analysis', sa.Text(), nullable=False),
            sa.Column('source', sa.String(length=20), nullable=True),
            sa.Column('status', sa.String(length=20), nullable=True),
            sa.Column('created_by', sa.String(length=80), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('reviewed_by', sa.String(length=80), nullable=True),
            sa.Column('reviewed_at', sa.DateTime(), nullable=True),
            sa.Column('review_note', sa.String(length=200), nullable=True),
        )
        op.create_index('ix_question_analysis_review_question_id',
                        'question_analysis_review', ['question_id'])
        op.create_index('ix_question_analysis_review_status',
                        'question_analysis_review', ['status'])
        op.create_index('ix_question_analysis_review_created_at',
                        'question_analysis_review', ['created_at'])
    if 'question_basket_item' not in tables:
        op.create_table(
            'question_basket_item',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('owner_type', sa.String(length=16), nullable=False),
            sa.Column('owner_id', sa.Integer(), nullable=False),
            sa.Column('question_id', sa.Integer(),
                      sa.ForeignKey('question.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('owner_type', 'owner_id', 'question_id',
                                name='uq_question_basket_owner_question'),
        )
        op.create_index('ix_question_basket_item_owner_id',
                        'question_basket_item', ['owner_id'])
        op.create_index('ix_question_basket_item_question_id',
                        'question_basket_item', ['question_id'])


def downgrade():
    tables = _tables()
    for name in ('question_basket_item', 'question_analysis_review',
                 'answer_behavior'):
        if name in tables:
            op.drop_table(name)
