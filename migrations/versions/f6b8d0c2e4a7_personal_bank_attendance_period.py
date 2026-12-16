"""教师个人题库/通用知识点/难度字段与节次考勤表（v33）。"""
from alembic import op
import sqlalchemy as sa

revision = 'f6b8d0c2e4a7'
down_revision = 'f4a6c8e0d2b5'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table):
    try:
        return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}
    except Exception:
        return set()


def upgrade():
    cols = _columns('question')
    if cols:
        if 'owner_teacher_id' not in cols:
            op.add_column('question', sa.Column('owner_teacher_id', sa.Integer(),
                                                nullable=True))
            op.create_index('ix_question_owner_teacher_id', 'question',
                            ['owner_teacher_id'])
        if 'knowledge_point' not in cols:
            op.add_column('question', sa.Column('knowledge_point',
                                                sa.String(length=200),
                                                nullable=True))
            op.create_index('ix_question_knowledge_point', 'question',
                            ['knowledge_point'])
        if 'difficulty' not in cols:
            op.add_column('question', sa.Column('difficulty', sa.Float(),
                                                nullable=True))
    if 'attendance_period_mark' not in _tables():
        op.create_table(
            'attendance_period_mark',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('record_date', sa.Date(), nullable=False),
            sa.Column('class_id', sa.Integer(),
                      sa.ForeignKey('classes.id'), nullable=False),
            sa.Column('student_id', sa.Integer(),
                      sa.ForeignKey('student.id'), nullable=False),
            sa.Column('period_name', sa.String(length=50), nullable=False),
            sa.Column('status', sa.String(length=10), nullable=False,
                      server_default='offline'),
            sa.Column('note', sa.String(length=200), nullable=True),
            sa.Column('marked_by', sa.String(length=80), nullable=True),
            sa.Column('marked_at', sa.DateTime(), nullable=True),
            sa.UniqueConstraint('record_date', 'class_id', 'student_id',
                                'period_name',
                                name='uq_attendance_period_mark'),
        )
        op.create_index('ix_attendance_period_mark_record_date',
                        'attendance_period_mark', ['record_date'])
        op.create_index('ix_attendance_period_mark_class_id',
                        'attendance_period_mark', ['class_id'])
        op.create_index('ix_attendance_period_mark_student_id',
                        'attendance_period_mark', ['student_id'])
        op.create_index('ix_attendance_period_date_class_period',
                        'attendance_period_mark',
                        ['record_date', 'class_id', 'period_name'])


def downgrade():
    if 'attendance_period_mark' in _tables():
        op.drop_table('attendance_period_mark')
    cols = _columns('question')
    for name in ('difficulty', 'knowledge_point', 'owner_teacher_id'):
        if name in cols:
            op.drop_column('question', name)
