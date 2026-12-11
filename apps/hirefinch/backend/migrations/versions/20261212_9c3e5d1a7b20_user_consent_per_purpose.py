"""Consent per purpose of processing (AI help, equal-opportunity answers).

No rows are filled in: existing accounts have not answered yet, so the web app asks them once,
and until then neither purpose is used for them.

Revision ID: 9c3e5d1a7b20
Revises: 4642461c1aaa
Create Date: 2026-12-12 00:27:49.715624
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '9c3e5d1a7b20'
down_revision: str | None = '4642461c1aaa'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('user_consent',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('purpose', sa.String(length=40), nullable=False),
    sa.Column('granted', sa.Boolean(), nullable=False),
    sa.Column('notice_version', sa.String(length=20), nullable=False),
    sa.Column('source', sa.String(length=20), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], name=op.f('fk_user_consent_user_id_app_user'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_consent')),
    sa.UniqueConstraint('user_id', 'purpose', name=op.f('uq_user_consent_user_id_purpose'))
    )
    with op.batch_alter_table('user_consent', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_user_consent_user_id'), ['user_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('user_consent', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_user_consent_user_id'))

    op.drop_table('user_consent')
