"""Fill the as-written salary columns (amount, currency, period) of jobs stored before they existed.

Run with ``hirefinch backfill-salaries`` after migration 6b649b29a826. It reads each job's stored
``salary_text`` (the pay as the posting or connector gave it), never the network, and writes only rows
whose ``salary_currency`` is still empty, so it is safe to stop and run again. The LPA columns, which
filters and matching use, are left as they are.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import JobPosting
from ..jobs.parser import parse_salary


async def backfill_salaries(db: AsyncSession, *, batch_size: int = 500, apply: bool = False) -> dict[str, int]:
    """Without ``apply`` it only counts. With it, each batch is committed before the next is read."""
    counts = {"checked": 0, "filled": 0, "unreadable": 0}
    last_id = 0
    while True:
        rows = (await db.execute(
            select(JobPosting.id, JobPosting.salary_text)
            .where(JobPosting.id > last_id, JobPosting.salary_currency.is_(None), JobPosting.salary_text.is_not(None))
            .order_by(JobPosting.id).limit(batch_size)
        )).all()
        if not rows:
            return counts
        last_id = rows[-1].id
        for job_id, text in rows:
            counts["checked"] += 1
            salary = parse_salary(text, None, {})
            if salary.currency is None:
                counts["unreadable"] += 1
                continue
            counts["filled"] += 1
            if apply:
                await db.execute(update(JobPosting).where(JobPosting.id == job_id, JobPosting.salary_currency.is_(None))
                                 .values(salary_min=salary.min, salary_max=salary.max, salary_currency=salary.currency,
                                         salary_period=salary.period))
        if apply:
            await db.commit()
