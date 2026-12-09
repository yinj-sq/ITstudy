"""按班级发卷/收卷：exam_class_access 表（幂等）。"""
from alembic import op
import sqlalchemy as sa

revision = 'a4f7c2d9e610'
down_revision = 'f3c8b1d9a210'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'exam_class_access' in inspector.get_table_names():
        return
    op.create_table(
        'exam_class_access',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('exam_id', sa.Integer(),
                  sa.ForeignKey('exam.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('class_id', sa.Integer(),
                  sa.ForeignKey('classes.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('released_by', sa.Integer(),
                  sa.ForeignKey('teacher.id', ondelete='SET NULL'),
                  nullable=True),
        sa.Column('released_at', sa.DateTime(), nullable=True),
        sa.Column('collected_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint('exam_id', 'class_id',
                            name='uq_exam_class_access'),
    )
    op.create_index('ix_exam_class_access_exam_id',
                    'exam_class_access', ['exam_id'])
    op.create_index('ix_exam_class_access_class_id',
                    'exam_class_access', ['class_id'])
    op.create_index('ix_exam_class_access_released_by',
                    'exam_class_access', ['released_by'])


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if 'exam_class_access' not in inspector.get_table_names():
        return
    op.drop_table('exam_class_access')
