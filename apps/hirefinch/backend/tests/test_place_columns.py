"""Job place columns: filled at ingest, backfilled for older jobs, and the region filters built on them.

The comparison test runs the region filters the old way (normalising ``location`` inside SQL, kept below as
``_legacy_*``) and the new way (the stored columns) over a varied set of locations, and expects the same jobs.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from sqlalchemy import String, and_, func, or_, select, update

from hirefinch import geo
from hirefinch.api.jobs import _filtered, job_regions
from hirefinch.db import JobPosting, JobSource
from hirefinch.domain import Preferences, RawJob
from hirefinch.services.jobs import PLACE_FIELDS, backfill_places, ensure_sources, ingest

LOCATIONS = [
    "Bengaluru, Karnataka, India", "Bangalore", "BANGALORE", "Gurgaon / Noida", "Sector 62, Noida, Uttar Pradesh",
    "New Delhi", "Delhi NCR", "Mumbai (Hybrid)", "Navi Mumbai", "Thane", "Hyderabad | Chennai", "Kochi – Kerala",
    "Hybrid - Pune", "Remote; India", "Remote - US", "Remote", "remote", "Remote (Worldwide)", "Anywhere", "Global",
    "Work from home", "WFH", "Remote — EMEA", "Remote, Anywhere in the world", None, "", "London, U.K.", "U.S.",
    "Business Bay, Dubai", "Business Analyst hub", "Pune or London", "London or Pune", "Austin, TX, United States",
    "Toronto, ON, Canada", "São Paulo, Brazil", "München, Germany", "Zürich", "The Hague, Netherlands",
    "Ho Chi Minh City, Viet Nam", "Singapore", "Washington, D.C.", "NYC", "Bay Area, CA", "San Francisco, CA",
    "St. Louis, MO", "Riyadh, KSA", "Doha", "Sydney NSW", "Dublin 2, Ireland", "Berlin/Remote", "Inside IR35 (UK)",
    "ZÜRICH", "MÜNCHEN",
]
# Where the old SQL got it wrong and the columns get it right (they agree with geo.py, as /regions always did):
KNOWN_FIXES = {
    "Washington, D.C.": "', ' became two spaces in SQL, so the two-word term 'washington dc' never matched",
    "ZÜRICH": "SQLite's lower() folds ASCII only, so 'ZÜRICH' never matched 'zürich'",
    "MÜNCHEN": "the same, for 'münchen'",
}
MODES = ["remote", "onsite", "hybrid", None]
QUERIES = [
    "Bangalore", "bengaluru", "Delhi NCR", "NCR", "India", "IN", "in", "us", "USA", "United Kingdom", "uk", "Noida",
    "mumbai", "Mumbai Metropolitan Region", "MMR", "bay area", "remote", "pune", "London", "karnataka", "St. Louis",
    "Dubai", "new york", "nyc", "Zürich", "hague", "the netherlands", "germany", "viet nam", "xyz", "U.S.", "-", "a",
]


async def _ingest_all(sessionmaker, settings, user_id: int) -> None:
    raws = [RawJob(external_id=f"loc-{i}-{j}", url=f"https://careers.example.com/jobs/{i}-{j}",
                   title=f"Engineer {i}-{j}", company=f"Company {i}-{j}", location=location, work_mode=mode,
                   description="Build backend services in Python and SQL. 2+ years of experience.",
                   posted_at=date.today())
            for i, location in enumerate(LOCATIONS) for j, mode in enumerate(MODES)]
    async with sessionmaker() as db:
        await ensure_sources(db, user_id, mock=False)
        source = await db.scalar(select(JobSource).where(JobSource.user_id == user_id, JobSource.key == "manual"))
        stats = await ingest(db, settings, source, raws, Preferences())
        await db.commit()
    assert stats.new + stats.duplicates == len(raws)


# The old SQL from api/jobs.py, kept as the reference the columns are compared with.


def _legacy_norm_location():  # noqa: ANN202
    """SQL for ``geo.normalize(JobPosting.location)``: lower case, no dots, separators as spaces, space-padded."""
    expr = func.replace(func.lower(func.coalesce(JobPosting.location, "")), ".", "", type_=String)
    for ch in geo.SEPARATORS:
        expr = func.replace(expr, ch, " ", type_=String)
    return " " + expr + " "


def _legacy_any_place(terms: list[str]):  # noqa: ANN202
    norm = _legacy_norm_location()
    return or_(*(norm.like(f"% {t} %") for t in terms))  # bound parameters, never string-built SQL


def _legacy_worldwide_remote():  # noqa: ANN202
    """Remote roles open anywhere: no country named, or the location says worldwide/anywhere (``geo.is_worldwide``)."""
    norm = _legacy_norm_location()
    named_country = _legacy_any_place([t for c in geo.COUNTRIES for t in c.terms])
    bare = func.trim(norm)
    return and_(JobPosting.work_mode == "remote",
                or_(_legacy_any_place(list(geo.WORLDWIDE_TERMS)), and_(~named_country, or_(
                    bare == "", bare.in_(sorted(geo.REMOTE_ONLY)), JobPosting.location.is_(None)))))


def _legacy(country: str | None, include_remote: bool, location: str | None):  # noqa: ANN202
    """The region filters as they were: location text normalised in SQL."""
    clauses = []
    if location:
        terms = geo.place_terms(location)
        partial = func.lower(JobPosting.location).like(f"%{location.lower()}%")
        clauses.append(or_(partial, _legacy_any_place(terms)) if terms else partial)
    if country == "REMOTE":
        clauses.append(_legacy_worldwide_remote())
    elif country and geo.is_country_code(country):
        in_country = _legacy_any_place(list(geo.BY_CODE[country].terms))
        clauses.append(or_(in_country, _legacy_worldwide_remote()) if include_remote else in_country)
    return and_(*clauses) if clauses else True


def _reference(location: str | None, mode: str | None, country: str | None, include_remote: bool,
               query: str | None) -> bool:
    """The filters in Python, with geo.py: what /regions and preference matching have always used."""
    anywhere = mode == "remote" and geo.is_worldwide(location, mode)
    ok = True
    if query:
        ok = query.lower() in (location or "").lower() or geo.same_place(location, query)
    if country == "REMOTE":
        ok = ok and anywhere
    elif country:
        ok = ok and (country in geo.countries_of(location) or (include_remote and anywhere))
    return ok


def _new(user_id: int, country: str | None, include_remote: bool, location: str | None):  # noqa: ANN202
    return _filtered(user_id, None, None, None, location, None, None, None, None, None, None, None, None, True,
                     country, include_remote)


async def _ids(db, query) -> set[int]:  # noqa: ANN001
    return set((await db.scalars(query)).all())


async def test_columns_filter_like_the_sql_normalisation_did(sessionmaker, settings, user_id):
    await _ingest_all(sessionmaker, settings, user_id)
    scenarios = ([(code, remote, None) for code in [*geo.BY_CODE, "REMOTE"] for remote in (False, True)]
                 + [(None, False, q) for q in QUERIES] + [("IN", True, "pune"), ("GB", False, "london")])
    async with sessionmaker() as db:
        jobs = {job.id: job for job in (await db.scalars(select(JobPosting).where(JobPosting.user_id == user_id))).all()}
        assert len(jobs) > 150
        fixed = {i for i, job in jobs.items() if job.location in KNOWN_FIXES}
        nonempty = diverged = 0
        for country, include_remote, location in scenarios:
            old = await _ids(db, select(JobPosting.id).where(JobPosting.user_id == user_id,
                                                             _legacy(country, include_remote, location)))
            new = {job.id for job, _ in (await db.execute(_new(user_id, country, include_remote, location))).all()}
            why = (country, include_remote, location)
            assert new - fixed == old - fixed, (*why, sorted((new ^ old) - fixed))  # the same jobs, apart from fixes
            for i in fixed:
                job = jobs[i]
                assert (i in new) == _reference(job.location, job.work_mode, country, include_remote, location), (
                    *why, job.location, job.work_mode)
            diverged += new != old
            nonempty += bool(new) and len(new) < len(jobs)
        assert nonempty > 40  # the scenarios really select something
        assert diverged  # and the fixes really show

        # /jobs/regions: the same counts as counting countries over every location in Python.
        rows = (await db.execute(select(JobPosting.location, JobPosting.work_mode).where(
            JobPosting.user_id == user_id, JobPosting.is_duplicate.is_(False)))).all()
        expected = geo.region_counts([(loc, mode) for loc, mode in rows])
        assert (await job_regions(db, SimpleNamespace(id=user_id)))["regions"] == expected


@pytest.mark.parametrize("location,mode,country,others,city,scope", [
    ("Bengaluru, Karnataka, India", "onsite", "IN", None, "bengaluru", "none"),
    ("Bangalore", "hybrid", "IN", None, "bengaluru", "none"),
    ("Gurgaon / Noida", None, "IN", None, "gurugram", "none"),
    ("Remote - US", "remote", "US", None, None, "country"),
    ("Remote", "remote", None, None, None, "anywhere"),
    (None, "remote", None, None, None, "anywhere"),
    ("Worldwide", "onsite", None, None, None, "none"),
    ("London or Pune", None, "GB", " IN ", "london", "none"),
    ("Business Analyst hub", "onsite", None, None, None, "none"),
    ("Delhi", None, "IN", None, "new delhi", "none"),
])
def test_locate(location, mode, country, others, city, scope):
    place = geo.locate(location, mode)
    assert (place.country, place.other_countries, place.city, place.remote_scope) == (country, others, city, scope)
    assert place.norm == geo.normalize(location)


def test_every_country_name_is_one_of_its_terms():
    """The location filter reads a country query from the country columns, which equals matching its terms."""
    for c in geo.COUNTRIES:
        assert c.name.lower() in c.terms
    for nickname, code in geo._COUNTRY_NICKNAMES.items():
        assert len(nickname) <= 3 or nickname in geo.BY_CODE[code].terms


async def test_ingest_fills_and_updates_place(sessionmaker, settings, user_id):
    raw = RawJob(external_id="x1", url="https://careers.example.com/jobs/x1", title="Engineer", company="Acme",
                 location="Bangalore", work_mode="onsite", posted_at=date.today(),
                 description="Build backend services in Python and SQL. 2+ years of experience.")
    async with sessionmaker() as db:
        await ensure_sources(db, user_id, mock=False)
        source = await db.scalar(select(JobSource).where(JobSource.user_id == user_id, JobSource.key == "manual"))
        await ingest(db, settings, source, [raw], Preferences())
        await db.commit()
        job = await db.scalar(select(JobPosting).where(JobPosting.external_id == "x1"))
        assert (job.country, job.city, job.remote_scope, job.location_norm) == ("IN", "bengaluru", "none", " bangalore ")
        # The source re-sends it, now remote: the work mode and so the remote scope are re-derived.
        raw = raw.model_copy(update={"work_mode": "remote", "description": raw.description + " Fully remote."})
        await ingest(db, settings, source, [raw], Preferences())
        await db.commit()
        await db.refresh(job)
        assert (job.work_mode, job.remote_scope) == ("remote", "country")


async def test_backfill_fills_old_jobs_once_and_keeps_updated_at(sessionmaker, settings, user_id):
    await _ingest_all(sessionmaker, settings, user_id)
    async with sessionmaker() as db:
        # As if ingested before the columns existed.
        await db.execute(update(JobPosting).values(**dict.fromkeys(PLACE_FIELDS)))
        await db.commit()
        before = dict((await db.execute(select(JobPosting.id, JobPosting.updated_at))).all())
        total = len(before)

        assert await backfill_places(db, apply=False, batch_size=7) == {"checked": total, "changed": total}
        assert await db.scalar(select(func.count()).where(JobPosting.location_norm.is_not(None))) == 0  # dry run

        assert await backfill_places(db, batch_size=7) == {"checked": total, "changed": total}
        assert await backfill_places(db, batch_size=7) == {"checked": 0, "changed": 0}  # nothing left
        assert await backfill_places(db, everything=True) == {"checked": total, "changed": 0}  # idempotent
        after = dict((await db.execute(select(JobPosting.id, JobPosting.updated_at))).all())
        assert after == before

        for job in (await db.scalars(select(JobPosting))).all():
            place = geo.locate(job.location, job.work_mode)
            assert (job.location_norm, job.country, job.other_countries, job.city, job.remote_scope) == (
                place.norm, place.country, place.other_countries, place.city, place.remote_scope)

        # A job whose stored place is stale (geo.py learned a place) is fixed by --all only.
        job = await db.scalar(select(JobPosting).where(JobPosting.country == "IN").limit(1))
        await db.execute(update(JobPosting).where(JobPosting.id == job.id).values(country="ZZ"))
        await db.commit()
        assert (await backfill_places(db))["changed"] == 0
        assert (await backfill_places(db, everything=True))["changed"] == 1


async def test_saved_search_with_country_uses_the_columns(sessionmaker, settings, user_id):
    from hirefinch.services.reminders import matching

    await _ingest_all(sessionmaker, settings, user_id)
    async with sessionmaker() as db:
        rows = (await db.execute(matching(user_id, {"country": "IN", "include_remote": True}))).all()
        assert rows
        assert all(job.country == "IN" or "IN" in (job.other_countries or "") or job.remote_scope == "anywhere"
                   for job, *_ in rows)
        assert any(job.remote_scope == "anywhere" for job, *_ in rows)

