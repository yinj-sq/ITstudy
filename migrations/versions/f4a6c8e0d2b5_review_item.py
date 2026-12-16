"""错题复习持久化表 review_item（v32）。"""
from alembic import op
import sqlalchemy as sa

revision = 'f4a6c8e0d2b5'
down_revision = 'e2a4c6b8d0f3'
branch_labels = None
depends_on = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade():
    if 'review_item' in _tables():
        return
    op.create_table(
        'review_item',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('student_id', sa.Integer(),
                  sa.ForeignKey('student.id'), nullable=False),
        sa.Column('item_key', sa.String(length=64), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=True),
        sa.Column('question_id', sa.Integer(), nullable=True),
        sa.Column('sub_id', sa.Integer(), nullable=True),
        sa.Column('wrong_count', sa.Integer(), nullable=True),
        sa.Column('interval_days', sa.Integer(), nullable=True),
        sa.Column('last_wrong_time', sa.DateTime(), nullable=True),
        sa.Column('next_review_at', sa.DateTime(), nullable=True),
        sa.Column('last_reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('student_id', 'item_key',
                            name='uq_review_item_student_key'),
    )
    op.create_index('ix_review_item_student_id',
                    'review_item', ['student_id'])
    op.create_index('ix_review_item_next_review_at',
                    'review_item', ['next_review_at'])
    op.create_index('ix_review_item_student_next',
                    'review_item', ['student_id', 'next_review_at'])


def downgrade():
    if 'review_item' in _tables():
        op.drop_table('review_item')
