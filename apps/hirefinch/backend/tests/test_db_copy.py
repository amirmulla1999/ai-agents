"""Copying a SQLite database into an empty one: the move to PostgreSQL. The target is the test database,
so with HIREFINCH_TEST_DATABASE_URL set this runs SQLite → PostgreSQL."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from hirefinch.db import AppUser, AuditEvent, Base, SavedSearch, UserConsent, create_sessionmaker
from hirefinch.services import db_copy
from hirefinch.services.db_copy import CopyError, copy_database

from .conftest import make_user

REVISION = "test-revision"


async def _stamp(engine, revision: str = REVISION) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"))
        await conn.execute(text("DELETE FROM alembic_version"))
        await conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": revision})


@pytest.fixture
async def source(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'home.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _stamp(engine)
    make = create_sessionmaker(engine)
    uid = await make_user(make, "riya@example.com")
    await make_user(make, "dev@example.com")
    async with make() as db:
        db.add(SavedSearch(user_id=uid, name="Pune backend", filters={"q": "java", "country": "IN"}, notify=True,
                           notified_on=date(2026, 12, 1)))
        db.add(AuditEvent(user_id=uid, actor="user", action="account.login", message="signed in", details={"ip": "x"}))
        await db.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
def target(sessionmaker):
    return sessionmaker.kw["bind"]


async def test_counts_first_then_copies_everything_and_checks_it(source, target):
    await _stamp(target)
    dry = await copy_database(source, target)
    assert not dry.copied and dry.rows["app_user"] == 2 and dry.rows["user_consent"] == 4
    async with target.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(AppUser.__table__)) == 0  # a dry run writes nothing

    report = await copy_database(source, target, apply=True, batch_size=1)  # several batches per table
    assert report.copied and report.total == dry.total
    make = create_sessionmaker(target)
    async with make() as db:
        search = await db.scalar(select(SavedSearch))
        assert search.filters == {"q": "java", "country": "IN"} and search.notify is True
        assert (await db.scalar(select(AuditEvent))).at.utcoffset() is not None or target.dialect.name == "sqlite"
        # New rows get new ids after the copied ones (PostgreSQL sequences were moved on).
        new = AppUser(email="new@example.com", password_hash="x", role="user", status="active")
        db.add(new)
        await db.commit()
        assert new.id == 3
        assert await db.scalar(select(func.count()).select_from(UserConsent)) == 4


async def test_never_copies_into_a_database_with_rows(source, target, sessionmaker):
    await _stamp(target)
    await make_user(sessionmaker, "someone@example.com")
    with pytest.raises(CopyError, match="already has rows in app_user"):
        await copy_database(source, target, apply=True)


async def test_both_must_be_at_the_same_migration(source, target):
    await _stamp(target, "older")
    with pytest.raises(CopyError, match="same revision"):
        await copy_database(source, target, apply=True)


async def test_a_mismatch_leaves_the_target_empty(source, target, monkeypatch):
    await _stamp(target)
    calls = {"n": 0}
    real = db_copy._checksum

    async def lying(conn, table, batch_size):
        calls["n"] += 1
        n, digest = await real(conn, table, batch_size)
        return n, digest + ("x" if table.name == "saved_search" and calls["n"] % 2 == 0 else "")

    monkeypatch.setattr(db_copy, "_checksum", lying)
    with pytest.raises(CopyError, match="saved_search: the copy does not match"):
        await copy_database(source, target, apply=True)
    async with target.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(AppUser.__table__)) == 0  # rolled back
