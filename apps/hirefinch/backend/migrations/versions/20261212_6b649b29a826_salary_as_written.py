"""job_posting: salary as written (amounts, ISO 4217 currency, period) beside the LPA values

Revision ID: 6b649b29a826
Revises: 4642461c1aaa
Create Date: 2026-12-12 10:00:00.000000

Adds four nullable columns; nothing else changes and no rows are written, so the upgrade is instant on
SQLite and PostgreSQL and the app keeps working before the values are filled. Existing jobs get their
values from ``hirefinch backfill-salaries`` (a CLI command, run after this migration), which re-reads
each job's ``salary_text`` in batches and only fills rows whose ``salary_currency`` is still empty.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '6b649b29a826'
down_revision: str | None = '4642461c1aaa'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('job_posting', schema=None) as batch_op:
        batch_op.add_column(sa.Column('salary_min', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('salary_max', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('salary_currency', sa.String(length=3), nullable=True))
        batch_op.add_column(sa.Column('salary_period', sa.String(length=8), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('job_posting', schema=None) as batch_op:
        batch_op.drop_column('salary_period')
        batch_op.drop_column('salary_currency')
        batch_op.drop_column('salary_max')
        batch_op.drop_column('salary_min')
