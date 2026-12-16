"""考勤状态人工标注字段与请假申请表（v30）。"""
from alembic import op
import sqlalchemy as sa

revision = 'c9e1f3a5b7d2'
down_revision = 'b8d0f2e4a6c9'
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
    cols = _columns('attendance_record')
    if cols:
        if 'is_manual' not in cols:
            op.add_column('attendance_record', sa.Column(
                'is_manual', sa.Boolean(), nullable=False,
                server_default=sa.false()))
        if 'mark_note' not in cols:
            op.add_column('attendance_record', sa.Column(
                'mark_note', sa.String(length=200), nullable=True))
        if 'marked_by' not in cols:
            op.add_column('attendance_record', sa.Column(
                'marked_by', sa.String(length=80), nullable=True))
        if 'marked_at' not in cols:
            op.add_column('attendance_record', sa.Column(
                'marked_at', sa.DateTime(), nullable=True))
    if 'attendance_leave' not in _tables():
        op.create_table(
            'attendance_leave',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('student_id', sa.Integer(),
                      sa.ForeignKey('student.id'), nullable=False),
            sa.Column('class_id', sa.Integer(),
                      sa.ForeignKey('classes.id'), nullable=False),
            sa.Column('leave_date', sa.Date(), nullable=False),
            sa.Column('leave_type', sa.String(length=20), nullable=False),
            sa.Column('reason', sa.String(length=500), nullable=True),
            sa.Column('status', sa.String(length=20), nullable=False,
                      server_default='pending'),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('reviewed_by', sa.String(length=80), nullable=True),
            sa.Column('reviewed_at', sa.DateTime(), nullable=True),
            sa.Column('review_note', sa.String(length=200), nullable=True),
            sa.UniqueConstraint('student_id', 'leave_date',
                                name='uq_attendance_leave_student_date'),
        )
        op.create_index('ix_attendance_leave_student_id',
                        'attendance_leave', ['student_id'])
        op.create_index('ix_attendance_leave_class_id',
                        'attendance_leave', ['class_id'])
        op.create_index('ix_attendance_leave_leave_date',
                        'attendance_leave', ['leave_date'])
        op.create_index('ix_attendance_leave_status',
                        'attendance_leave', ['status'])
        op.create_index('ix_attendance_leave_created_at',
                        'attendance_leave', ['created_at'])
        op.create_index('ix_attendance_leave_date_class',
                        'attendance_leave', ['leave_date', 'class_id'])


def downgrade():
    if 'attendance_leave' in _tables():
        op.drop_table('attendance_leave')
    cols = _columns('attendance_record')
    for name in ('marked_at', 'marked_by', 'mark_note', 'is_manual'):
        if name in cols:
            op.drop_column('attendance_record', name)
