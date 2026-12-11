"""employer organizations: account type, organization, org_member, org verification tokens

Revision ID: b7e2c4a91f30
Revises: 69d7dfe45c49
Create Date: 2026-12-11 16:30:00.000000

Phase 1 of employer accounts: company pages, seats and verification by a work email. Works on SQLite
(batch mode rebuilds ``app_user`` and ``auth_token``) and PostgreSQL. Existing accounts become
``seeker``, which is what every account was before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = 'b7e2c4a91f30'
down_revision: str | None = '69d7dfe45c49'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERIFIED = sa.text('verified_at IS NOT NULL')


def upgrade() -> None:
    op.create_table('organization',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('domain', sa.String(length=253), nullable=False),
    sa.Column('website', sa.String(length=500), nullable=True),
    sa.Column('logo_url', sa.String(length=500), nullable=True),
    sa.Column('size', sa.String(length=16), nullable=True),
    sa.Column('industry', sa.String(length=100), nullable=True),
    sa.Column('hq_country', sa.String(length=2), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('verification_method', sa.String(length=16), nullable=True),
    sa.Column('verified_by_id', sa.Integer(), nullable=True),
    sa.Column('created_by_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['created_by_id'], ['app_user.id'], name=op.f('fk_organization_created_by_id_app_user'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['verified_by_id'], ['app_user.id'], name=op.f('fk_organization_verified_by_id_app_user'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_organization'))
    )
    with op.batch_alter_table('organization', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_organization_domain'), ['domain'], unique=False)
        batch_op.create_index('uq_organization_verified_domain', ['domain'], unique=True,
                              sqlite_where=VERIFIED, postgresql_where=VERIFIED)

    op.create_table('org_member',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('organization_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('invited_by_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('joined_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['invited_by_id'], ['app_user.id'], name=op.f('fk_org_member_invited_by_id_app_user'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id'], ['organization.id'], name=op.f('fk_org_member_organization_id_organization'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], name=op.f('fk_org_member_user_id_app_user'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_org_member')),
    sa.UniqueConstraint('organization_id', 'email', name=op.f('uq_org_member_organization_id_email')),
    sa.UniqueConstraint('organization_id', 'user_id', name=op.f('uq_org_member_organization_id_user_id'))
    )
    with op.batch_alter_table('org_member', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_org_member_email'), ['email'], unique=False)
        batch_op.create_index(batch_op.f('ix_org_member_organization_id'), ['organization_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_org_member_user_id'), ['user_id'], unique=False)

    with op.batch_alter_table('app_user', schema=None) as batch_op:
        batch_op.add_column(sa.Column('account_type', sa.String(length=16), server_default='seeker', nullable=False))

    with op.batch_alter_table('auth_token', schema=None) as batch_op:
        batch_op.add_column(sa.Column('organization_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('email', sa.String(length=320), nullable=True))
        batch_op.create_index(batch_op.f('ix_auth_token_organization_id'), ['organization_id'], unique=False)
        batch_op.create_foreign_key(batch_op.f('fk_auth_token_organization_id_organization'), 'organization',
                                    ['organization_id'], ['id'], ondelete='CASCADE')


def downgrade() -> None:
    # Organisation verification links are meaningless without organisations: drop them first.
    op.execute(sa.text("DELETE FROM auth_token WHERE purpose = 'verify_org'"))
    with op.batch_alter_table('auth_token', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_auth_token_organization_id_organization'), type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_auth_token_organization_id'))
        batch_op.drop_column('email')
        batch_op.drop_column('organization_id')

    with op.batch_alter_table('app_user', schema=None) as batch_op:
        batch_op.drop_column('account_type')

    with op.batch_alter_table('org_member', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_org_member_user_id'))
        batch_op.drop_index(batch_op.f('ix_org_member_organization_id'))
        batch_op.drop_index(batch_op.f('ix_org_member_email'))

    op.drop_table('org_member')
    with op.batch_alter_table('organization', schema=None) as batch_op:
        batch_op.drop_index('uq_organization_verified_domain', sqlite_where=VERIFIED, postgresql_where=VERIFIED)
        batch_op.drop_index(batch_op.f('ix_organization_domain'))

    op.drop_table('organization')
