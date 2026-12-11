"""Everything HireFinch keeps about one person, as a zip they can download (right of access and portability,
India's DPDP Act and GDPR).

One JSON file per table with only that person's rows, and their own files (master resumes, generated resumes,
the local mailbox). Left out on purpose:
- sign-in secrets: the password and two-factor hashes, session, API and email-link tokens, and the saved
  secrets of connected services (they would let anyone holding the zip act as the person);
- shared records: an organisation belongs to all its members, so only the person's membership is included.
"""

from __future__ import annotations

import json
import tempfile
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Table, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import BRAND, Settings
from ..db import AppUser, Base
from ..db.paths import StoredPath

# Whole tables that hold only credentials, or rows shared with other people.
SKIP_TABLES = frozenset({"api_token", "user_session", "auth_token", "organization", "platform_setting", "scheduled_task"})
# Columns that are credentials wherever they appear.
SKIP_COLUMNS = frozenset({"password_hash", "totp_secret", "secret", "token_hash", "idempotency_key"})

README = f"""Your {BRAND} data

data/<table>.json   every record kept about you, one file per kind (jobs, matches, applications, emails,
                    settings, the activity log, ...). Dates are in UTC.
files/masters/      the resumes you uploaded
files/generated/    resumes tailored for each job and application records
files/mailbox/      emails written to the local mailbox for you

Not included: your password, two-factor and sign-in tokens, and the saved secrets of connected services
(for your safety), and organisation records shared with other members.
"""


def _plain(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return None
    return value


def _columns(table: Table) -> list:
    return [c for c in table.columns if c.name not in SKIP_COLUMNS]


def _row(columns: list, row: Any) -> dict[str, Any]:
    out = {}
    for column, value in zip(columns, row, strict=True):
        if isinstance(column.type, StoredPath) and value:
            value = Path(value).name  # the file is in files/; the server's folders are not the person's business
        out[column.name] = _plain(value)
    return out


async def _rows(db: AsyncSession, table: Table, where: Any) -> list[dict[str, Any]]:
    columns = _columns(table)
    result = await db.execute(select(*columns).where(where).order_by(*table.primary_key.columns))
    return [_row(columns, r) for r in result.all()]


async def collect(db: AsyncSession, user_id: int) -> dict[str, list[dict[str, Any]]]:
    """Each table's rows that belong to the person: their own (``user_id``), or children of those."""
    tables = {t.name: t for t in Base.metadata.sorted_tables if t.name not in SKIP_TABLES}
    out: dict[str, list[dict[str, Any]]] = {"app_user": await _rows(db, AppUser.__table__, AppUser.__table__.c.id == user_id)}
    for name, table in tables.items():
        if name == "app_user":
            continue
        if "user_id" in table.c:
            out[name] = await _rows(db, table, table.c.user_id == user_id)
            continue
        # A child row with no owner column of its own (a job's requirements, an application's answers):
        # it is the person's when its parent is.
        for fk in table.foreign_keys:
            parent = fk.column.table
            if parent.name in tables and "user_id" in parent.c:
                mine = select(fk.column).where(parent.c.user_id == user_id)
                out[name] = await _rows(db, table, fk.parent.in_(mine))
                break
    return {name: rows for name, rows in out.items() if rows}


def _add_folder(archive: zipfile.ZipFile, folder: Path, prefix: str) -> None:
    if not folder.is_dir():
        return
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            archive.write(path, f"{prefix}/{path.relative_to(folder).as_posix()}")


async def build_zip(db: AsyncSession, settings: Settings, user_id: int) -> Path:
    """Write the zip to a private temporary file; the caller sends it and deletes it."""
    data = await collect(db, user_id)
    handle = tempfile.NamedTemporaryFile(prefix="hirefinch-export-", suffix=".zip", delete=False)  # noqa: SIM115
    path = Path(handle.name)
    handle.close()
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.txt", README)
            for name, rows in data.items():
                archive.writestr(f"data/{name}.json", json.dumps(rows, indent=2, ensure_ascii=False))
            _add_folder(archive, settings.data_dir / "masters" / str(user_id), "files/masters")
            _add_folder(archive, settings.artifacts_dir / "users" / str(user_id), "files/generated")
            _add_folder(archive, settings.data_dir / "mailbox" / str(user_id), "files/mailbox")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
