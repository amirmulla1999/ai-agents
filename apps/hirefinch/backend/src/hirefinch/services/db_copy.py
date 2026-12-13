"""Copy every table from one HireFinch database into an empty one (the move from SQLite to PostgreSQL).

The target must already have the schema (``alembic upgrade head``) at the same revision as the source, and
no rows: the copy never merges into or overwrites a database in use. It runs in one transaction on the
target, so an error leaves it as empty as before. Tables are copied parent before child, a batch at a time
with bound parameters; PostgreSQL id sequences are moved past the copied ids; and afterwards every table's
row count and a checksum of its rows are compared between the two databases.

Rows are read and written through the models' own column types, so JSON, booleans, stored file paths
(``data:…`` keys, see ``db/paths.py``) and times convert the same way the app converts them. SQLite keeps
times without a zone; they are UTC (``db.base.aware``) and are written as such.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, Table, func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ..db import Base
from ..db.base import aware


class CopyError(RuntimeError):
    pass


@dataclass
class CopyReport:
    revision: str | None
    rows: dict[str, int] = field(default_factory=dict)
    copied: bool = False

    @property
    def total(self) -> int:
        return sum(self.rows.values())


def _tables() -> list[Table]:
    return list(Base.metadata.sorted_tables)  # parents before children


async def _revision(conn: AsyncConnection) -> str | None:
    try:
        return await conn.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception as exc:  # unreadable, or not a migrated HireFinch database
        raise CopyError(f"cannot read its migration revision ({type(exc).__name__}: {exc}); is it a HireFinch "
                        "database at `alembic upgrade head`?") from exc


def _normal(table: Table, row: dict[str, Any]) -> dict[str, Any]:
    """A row with times in UTC, as both databases mean them."""
    out = dict(row)
    for col in table.columns:
        if isinstance(col.type, DateTime) and isinstance(out.get(col.name), datetime):
            out[col.name] = aware(out[col.name])
    return out


def _order(table: Table) -> list[Any]:
    return list(table.primary_key.columns) or list(table.columns)


async def _rows(conn: AsyncConnection, table: Table, batch_size: int):
    offset = 0
    while True:
        batch = (await conn.execute(select(table).order_by(*_order(table)).limit(batch_size).offset(offset))).mappings().all()
        if not batch:
            return
        yield [_normal(table, dict(r)) for r in batch]
        offset += len(batch)


def _digest_update(h: Any, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        h.update(json.dumps(row, sort_keys=True, default=lambda v: v.isoformat() if isinstance(v, datetime) else str(v))
                 .encode())


async def _checksum(conn: AsyncConnection, table: Table, batch_size: int) -> tuple[int, str]:
    h, n = hashlib.sha256(), 0
    async for rows in _rows(conn, table, batch_size):
        _digest_update(h, rows)
        n += len(rows)
    return n, h.hexdigest()


async def copy_database(source: AsyncEngine, target: AsyncEngine, *, apply: bool = False,
                        batch_size: int = 500) -> CopyReport:
    """Count (``apply=False``) or copy every model table from ``source`` into the empty ``target``."""
    tables = _tables()
    async with source.connect() as src, target.begin() as dst:
        revision, target_revision = await _revision(src), await _revision(dst)
        if revision != target_revision:
            raise CopyError(f"the source is at revision {revision} and the target at {target_revision}; "
                            "upgrade both to the same revision first")
        report = CopyReport(revision)
        for table in tables:
            report.rows[table.name] = await src.scalar(select(func.count()).select_from(table)) or 0
            if await dst.scalar(select(func.count()).select_from(table)):
                raise CopyError(f"the target already has rows in {table.name}; copy only into an empty database")
        if not apply:
            return report

        for table in tables:
            async for rows in _rows(src, table, batch_size):
                await dst.execute(table.insert(), rows)
        if dst.dialect.name == "postgresql":
            for table in tables:
                pk = list(table.primary_key.columns)
                if len(pk) == 1 and isinstance(pk[0].type, Integer) and pk[0].autoincrement in (True, "auto"):
                    # Identifiers come from the models, never from input; values are bound.
                    await dst.execute(text(
                        f'SELECT setval(pg_get_serial_sequence(:t, :c), COALESCE(MAX("{pk[0].name}"), 1), '
                        f'MAX("{pk[0].name}") IS NOT NULL) FROM "{table.name}"'), {"t": table.name, "c": pk[0].name})
        for table in tables:
            if await _checksum(src, table, batch_size) != await _checksum(dst, table, batch_size):
                raise CopyError(f"{table.name}: the copy does not match the source; nothing was kept")
        report.copied = True
    return report
