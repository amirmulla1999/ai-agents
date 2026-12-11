"""Salaries kept as written (amount, currency, period) beside the LPA values filters and matching compare."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select, update

from hirefinch.db import JobPosting, JobSource
from hirefinch.domain import Preferences, RawJob
from hirefinch.jobs.parser import job_salary_label, parse_job, parse_salary, salary_label
from hirefinch.services import settings_store as store
from hirefinch.services.jobs import ensure_sources, ingest, rescore
from hirefinch.services.resumes import store_master
from hirefinch.services.salaries import backfill_salaries

FX = {"USD": 84.0, "GBP": 106.0, "EUR": 91.0}
BACKEND = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- parser


@pytest.mark.parametrize("text,lo,hi,cur,period", [
    # USD annual
    ("Pay: $120,000 - $150,000", 120000, 150000, "USD", "year"),
    ("Base salary $120k–150k a year plus equity", 120000, 150000, "USD", "year"),
    ("Compensation: USD 140,000 per year", 140000, 140000, "USD", "year"),
    ("up to $150k", None, 150000, "USD", "year"),
    # GBP daily and hourly
    ("£450 - £550 per day, outside IR35", 450, 550, "GBP", "day"),
    ("Day rate: £500-£550", 500, 550, "GBP", "day"),
    ("£25 - £30 per hour", 25, 30, "GBP", "hour"),
    ("Hourly rate £25-£30", 25, 30, "GBP", "hour"),
    ("Up to £30 an hour", None, 30, "GBP", "hour"),
    # EUR monthly
    ("€4,000 - €5,000 per month", 4000, 5000, "EUR", "month"),
    ("Salary: EUR 4k/month gross", 4000, 4000, "EUR", "month"),
    # INR, stored in rupees a year
    ("CTC ₹ 25 - 35 LPA", 2500000, 3500000, "INR", "year"),
    ("Salary: INR 30,00,000 - 42,00,000 per annum", 3000000, 4200000, "INR", "year"),
    ("Up to 40 LPA", None, 4000000, "INR", "year"),
    ("Stipend ₹50,000 per month", 50000, 50000, "INR", "month"),
    # "from" keeps the top open
    ("from £60,000 p.a.", 60000, None, "GBP", "year"),
])
def test_salary_as_written(text, lo, hi, cur, period):
    salary = parse_salary(text, None, FX)
    assert (salary.min, salary.max, salary.currency, salary.period) == (lo, hi, cur, period)


@pytest.mark.parametrize("text,lo_lpa,hi_lpa", [
    ("$120,000 - $150,000", 100.8, 126.0),  # 120k × 84 / 1 lakh
    ("£450 - £550 per day", 119.2, 145.8),  # 250 working days
    ("£25 - £30 per hour", 53.0, 63.6),  # 2000 working hours
    ("€4,000 - €5,000 per month", 43.7, 54.6),
    ("Up to £30 an hour", None, 63.6),
    ("CTC ₹ 25 - 35 LPA", 25, 35),
])
def test_lpa_is_the_annual_value_at_your_exchange_rate(text, lo_lpa, hi_lpa):
    salary = parse_salary(text, None, FX)
    assert (salary.min_lpa, salary.max_lpa) == (lo_lpa, hi_lpa)


def test_without_a_rate_the_currency_is_kept_but_not_compared():
    salary = parse_salary("CAD 90,000 - 110,000", None, FX)
    assert (salary.min, salary.max, salary.currency) == (90000, 110000, "CAD")
    assert salary.min_lpa is None and salary.max_lpa is None


@pytest.mark.parametrize("text", [
    "Get a $50 voucher when you join",
    "We raised $20,000,000 last year",
    "We have a $250,000 budget",
    "£5 a day lunch allowance",
])
def test_money_that_is_not_pay_is_ignored(text):
    assert parse_salary(text, None, FX).currency is None


@pytest.mark.parametrize("text,lo,hi,period", [
    ("We raised $5M Series A. Salary: $140k", 140000, 140000, "year"),
    ("£500 per month car allowance. Salary £60,000 - £70,000", 60000, 70000, "year"),
    ("$20k signing bonus. Base $130k-$160k", 130000, 160000, "year"),
    ("salary of $95k plus bonus", 95000, 95000, "year"),
])
def test_pay_is_found_beside_other_money(text, lo, hi, period):
    salary = parse_salary(text, None, FX)
    assert (salary.min, salary.max, salary.period) == (lo, hi, period)


def test_connector_salary_keeps_its_period_and_currency():
    raw = RawJob(external_id="x", url="https://jobs.example.com/1", title="Engineer", company="Acme", description="Java",
                 salary_min=8000, salary_max=9000, salary_currency="eur", salary_period="month")
    parsed = parse_job(raw, "Java", FX)
    assert (parsed.salary_min, parsed.salary_max, parsed.salary_currency, parsed.salary_period) == (8000, 9000, "EUR", "month")
    assert parsed.salary_text == "€8,000–9,000 a month"
    assert parsed.salary_max_lpa == pytest.approx(98.3)


@pytest.mark.parametrize("args,label", [
    ((120000, 150000, "USD", "year"), "$120k–150k a year"),
    ((2500000, 3500000, "INR", "year"), "₹25–35 LPA"),
    ((None, 4000000, "INR", "year"), "up to ₹40 LPA"),
    ((450, 550, "GBP", "day"), "£450–550 a day"),
    ((25, 25, "GBP", "hour"), "£25 an hour"),
    ((4000, 5000, "EUR", "month"), "€4,000–5,000 a month"),
    ((60000, None, "GBP", "year"), "from £60k a year"),
    ((90000, 110000, "CAD", "year"), "CAD 90k–110k a year"),
    ((1200000, 1500000, "USD", "year"), "$1.2M–1.5M a year"),
])
def test_salary_label(args, label):
    assert salary_label(*args) == label


# ---------------------------------------------------------------- storing, rescoring, API


async def _ingest(urt, *raws: RawJob, prefs: Preferences | None = None) -> list[int]:
    async with urt.sessionmaker() as db:
        await ensure_sources(db, urt.user_id)
        source = await db.scalar(select(JobSource).where(JobSource.key == "mock", JobSource.user_id == urt.user_id))
        stats = await ingest(db, urt.settings, source, list(raws), prefs or await store.get_preferences(db, urt.user_id))
        await db.commit()
        return stats.new_ids


def _raw(key: str, pay: str = "", **kw) -> RawJob:
    return RawJob(posted_at=date.today(), external_id=key, url=f"https://jobs.example.com/{key}", title=f"Java Engineer {key}",
                  company=f"{key} Co", description=f"Requirements\n- Java, Spring Boot\n{pay}\nRemote.", apply_method="mock", **kw)


async def test_jobs_store_and_return_pay_as_written(client, urt):
    async with urt.sessionmaker() as db:
        await store.save_preferences(db, urt.user_id, Preferences(fx_rates_to_inr={"USD": 84}))
        await db.commit()
    usd, inr, none = await _ingest(urt, _raw("usd", "Salary: $120k–150k a year"), _raw("inr", "CTC 30-40 LPA"), _raw("none"))
    items = {j["id"]: j for j in (await client.get("/api/jobs")).json()["items"]}
    assert {k: items[usd][k] for k in ("salary_min", "salary_max", "salary_currency", "salary_period")} == {
        "salary_min": 120000, "salary_max": 150000, "salary_currency": "USD", "salary_period": "year"}
    assert items[usd]["salary_max_lpa"] == 126.0  # filters still compare LPA
    assert (items[inr]["salary_currency"], items[inr]["salary_min"]) == ("INR", 3000000)
    assert items[none]["salary_currency"] is None
    # The LPA filter sees the dollar job at its converted value.
    found = {j["id"] for j in (await client.get("/api/jobs?min_salary=120")).json()["items"]}
    assert usd in found and inr not in found
    csv_text = (await client.get("/api/jobs/export.csv")).text
    assert "salary_currency" in csv_text.splitlines()[0] and ",USD,year," in csv_text


async def test_rescore_keeps_a_connector_salary_and_converts_it_at_todays_rate(urt, resume_docx):
    async with urt.sessionmaker() as db:
        await store_master(db, urt.settings, urt.user_id, resume_docx, "cv.docx")
        await db.commit()
    [job_id] = await _ingest(urt, _raw("gbp", salary_min=50, salary_max=60, salary_currency="GBP", salary_period="hour"))
    async with urt.sessionmaker() as db:
        job = await db.get(JobPosting, job_id)
        assert (job.salary_currency, job.salary_period, job.salary_max_lpa) == ("GBP", "hour", None)  # no GBP rate yet
        await store.save_preferences(db, urt.user_id, Preferences(fx_rates_to_inr={"GBP": 100}))
        await rescore(db, urt.user_id)
        await db.commit()
        job = await db.get(JobPosting, job_id)
        assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (50, 60, "GBP", "hour")
        assert job.salary_max_lpa == 120.0 and job.parsed["salary_max_lpa"] == 120.0
        assert job_salary_label(job) == "£50–60 an hour"


# ---------------------------------------------------------------- backfill


async def test_backfill_fills_old_jobs_in_batches_and_is_idempotent(urt):
    ids = await _ingest(urt, _raw("a", "Salary: $120,000 - $150,000"), _raw("b", "CTC ₹ 25 - 35 LPA"),
                        _raw("c", "£450 - £550 per day"), _raw("d"),
                        _raw("e", salary_min=8000, salary_max=9000, salary_currency="EUR", salary_period="month"))
    async with urt.sessionmaker() as db:
        # As stored before this change: no as-written columns, and a connector label that was annualised.
        await db.execute(update(JobPosting).where(JobPosting.id.in_(ids))
                         .values(salary_min=None, salary_max=None, salary_currency=None, salary_period=None))
        await db.execute(update(JobPosting).where(JobPosting.id == ids[4]).values(salary_text="EUR 96,000–108,000 per year"))
        await db.commit()
        before = {j.id: (j.salary_min_lpa, j.salary_max_lpa, j.salary_text) for j in (await db.scalars(select(JobPosting))).all()}

        dry = await backfill_salaries(db, batch_size=2)
        assert dry == {"checked": 4, "filled": 4, "unreadable": 0}
        assert all(j.salary_currency is None for j in (await db.scalars(select(JobPosting))).all())  # counts only

        assert await backfill_salaries(db, batch_size=2, apply=True) == dry
        db.expunge_all()
        jobs = {j.id: j for j in (await db.scalars(select(JobPosting))).all()}
        got = {i: (jobs[i].salary_min, jobs[i].salary_max, jobs[i].salary_currency, jobs[i].salary_period) for i in ids}
        assert got == {ids[0]: (120000, 150000, "USD", "year"), ids[1]: (2500000, 3500000, "INR", "year"),
                       ids[2]: (450, 550, "GBP", "day"), ids[3]: (None, None, None, None),
                       ids[4]: (96000, 108000, "EUR", "year")}
        # The values filters and matching use are untouched.
        assert {j.id: (j.salary_min_lpa, j.salary_max_lpa, j.salary_text) for j in jobs.values()} == before

        assert await backfill_salaries(db, batch_size=2, apply=True) == {"checked": 0, "filled": 0, "unreadable": 0}


async def test_backfill_counts_text_it_cannot_read_and_moves_on(urt):
    [job_id] = await _ingest(urt, _raw("x"))
    async with urt.sessionmaker() as db:
        await db.execute(update(JobPosting).where(JobPosting.id == job_id).values(salary_text="competitive"))
        await db.commit()
        assert await backfill_salaries(db, batch_size=1, apply=True) == {"checked": 1, "filled": 0, "unreadable": 1}


# ---------------------------------------------------------------- migration


def _alembic(db: Path, tmp: Path, *args: str) -> str:
    env = {**os.environ, "HIREFINCH_DATABASE_URL": f"sqlite+aiosqlite:///{db}", "HIREFINCH_DATA_DIR": str(tmp / "data"),
           "HIREFINCH_ARTIFACTS_DIR": str(tmp / "artifacts"), "PYTHONPATH": str(BACKEND / "src")}
    done = subprocess.run([sys.executable, "-m", "alembic", "-c", str(BACKEND / "alembic.ini"), *args], cwd=tmp, env=env,
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _insert(conn: sqlite3.Connection, table: str, **values: object) -> None:
    """A row with the given values; every other required column gets a placeholder of its type."""
    for _, name, kind, notnull, default, _pk in conn.execute(f"PRAGMA table_info({table})"):
        if notnull and default is None and name not in values:
            kind = kind.upper()
            values[name] = 0 if kind in ("INTEGER", "BOOLEAN", "FLOAT") else "2026-01-01" if "DATE" in kind else "{}" if \
                kind == "JSON" else "x"
    names = ", ".join(values)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(values))})", list(values.values()))


def _columns(db: Path) -> set[str]:
    with sqlite3.connect(db) as conn:
        return {row[1] for row in conn.execute("PRAGMA table_info(job_posting)")}


def test_migration_adds_and_removes_the_columns_and_keeps_rows(tmp_path):
    db = tmp_path / "hf.db"
    new = {"salary_min", "salary_max", "salary_currency", "salary_period"}
    _alembic(db, tmp_path, "upgrade", "9c3e5d1a7b20")  # the revision before this one
    assert not new & _columns(db)
    with sqlite3.connect(db) as conn:
        _insert(conn, "app_user", id=1, email="a@example.com")
        _insert(conn, "job_source", id=1, user_id=1, key="mock")
        _insert(conn, "job_posting", id=1, user_id=1, source_id=1, salary_min_lpa=100.8, salary_max_lpa=126.0,
                salary_text="$120,000 - $150,000")
    _alembic(db, tmp_path, "upgrade", "6b649b29a826")
    assert new <= _columns(db)
    _alembic(db, tmp_path, "downgrade", "-1")
    assert not new & _columns(db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT salary_max_lpa, salary_text FROM job_posting").fetchall() == [(126.0, "$120,000 - $150,000")]
    _alembic(db, tmp_path, "upgrade", "head")
    _alembic(db, tmp_path, "check")  # the models and the migrated schema agree
