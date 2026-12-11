"""Reminders the scheduler sends through the outbox: follow up on unanswered applications, an offer's
deadline, and new jobs for saved searches.

Each is safe to run again: a follow-up exists once per job and is sent once until snoozed, an offer
deadline is reminded once per deadline, and a saved search emails at most once a day. The outbox's
per-user dedupe key backs each of these up.
"""

from __future__ import annotations

import inspect
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import Settings
from ..db import Application, FollowUp, JobOffer, JobPosting, JobStatus, SavedSearch, aware, utcnow
from ..notifications.outbox import enqueue
from .settings_store import get_policy_state

OFFER_REMIND_DAYS = 2  # remind this many days before an offer's deadline (and on the day)
ALERT_JOBS = 15  # jobs listed in one saved-search email


def _link(settings: Settings, job_id: int) -> str:
    return f"{settings.public_url.rstrip('/')}/jobs/{job_id}"


# ---------------------------------------------------------------- follow-ups


async def follow_ups(db: AsyncSession, settings: Settings, user_id: int, days: int, now: datetime) -> int:
    """Create a follow-up for each application sent ``days`` ago that still has no answer, and remind
    about the ones due. Returns how many reminders were queued."""
    if days <= 0:
        return 0
    cutoff = now - timedelta(days=days)
    waiting = (await db.execute(
        select(JobPosting.id, Application.submitted_at)
        .join(Application, Application.job_id == JobPosting.id)
        .outerjoin(FollowUp, FollowUp.job_id == JobPosting.id)
        .where(JobPosting.user_id == user_id, JobPosting.status == JobStatus.APPLIED,
               Application.submitted_at.is_not(None), Application.submitted_at <= cutoff, FollowUp.id.is_(None))
    )).all()
    for job_id, submitted_at in waiting:
        try:
            async with db.begin_nested():  # another run may have created it first
                db.add(FollowUp(user_id=user_id, job_id=job_id, due_at=aware(submitted_at) + timedelta(days=days)))
        except IntegrityError:
            pass
    due = (await db.execute(
        select(FollowUp, JobPosting).join(JobPosting, JobPosting.id == FollowUp.job_id)
        .where(FollowUp.user_id == user_id, FollowUp.due_at <= now, FollowUp.reminded_at.is_(None),
               FollowUp.dismissed_at.is_(None), JobPosting.status == JobStatus.APPLIED)
    )).all()
    for follow_up, job in due:
        body = "\n".join([
            f"You applied to {job.title} at {job.company} and have not heard back.", "",
            "A short, polite note to the recruiter or hiring manager often helps: say you are still interested "
            "and ask whether they need anything else from you.", "",
            f"Open the job: {_link(settings, job.id)}",
            "Snooze or dismiss this reminder on your dashboard.",
        ])
        await enqueue(db, user_id, "follow_up", f"follow-up-{job.id}-{now:%Y%m%d}",
                      f"Follow up: {job.title} at {job.company}", body)
        follow_up.reminded_at = now
    return len(due)


async def open_follow_ups(db: AsyncSession, user_id: int, now: datetime) -> list[tuple[FollowUp, JobPosting]]:
    """Follow-ups to show: due, not dismissed, and the job is still waiting for an answer."""
    return list((await db.execute(
        select(FollowUp, JobPosting).join(JobPosting, JobPosting.id == FollowUp.job_id)
        .where(FollowUp.user_id == user_id, FollowUp.dismissed_at.is_(None), FollowUp.due_at <= now,
               JobPosting.status == JobStatus.APPLIED)
        .order_by(FollowUp.due_at)
    )).all())


def snooze(follow_up: FollowUp, days: int, now: datetime) -> None:
    follow_up.due_at, follow_up.reminded_at = now + timedelta(days=days), None


def dismiss(follow_up: FollowUp, now: datetime) -> None:
    follow_up.dismissed_at = now


# ---------------------------------------------------------------- offers


async def offer_deadlines(db: AsyncSession, settings: Settings, user_id: int, today: date) -> int:
    rows = (await db.execute(
        select(JobOffer, JobPosting).join(JobPosting, JobPosting.id == JobOffer.job_id)
        .where(JobOffer.user_id == user_id, JobOffer.deadline.is_not(None), JobOffer.deadline >= today,
               JobOffer.deadline <= today + timedelta(days=OFFER_REMIND_DAYS), JobPosting.status == JobStatus.OFFER,
               or_(JobOffer.reminded_for.is_(None), JobOffer.reminded_for != JobOffer.deadline))
    )).all()
    for offer, job in rows:
        left = (offer.deadline - today).days
        when = "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days"
        body = "\n".join([
            f"The offer for {job.title} at {job.company} needs your answer {when} ({offer.deadline:%d %b %Y}).", "",
            *([f"Your notes: {offer.notes}", ""] if offer.notes else []),
            f"Open the job: {_link(settings, job.id)}",
        ])
        await enqueue(db, user_id, "offer_deadline", f"offer-deadline-{job.id}-{offer.deadline}",
                      f"Offer deadline {when}: {job.title} at {job.company}", body)
        offer.reminded_for = offer.deadline
    return len(rows)


# ---------------------------------------------------------------- saved searches


def matching(user_id: int, filters: dict[str, Any]):  # noqa: ANN201
    """The jobs list query for saved filters, as the Jobs page runs it."""
    from ..api.jobs import _filtered  # the Jobs page's own filters, so a saved search finds the same jobs

    args: dict[str, Any] = {}
    for name, param in inspect.signature(_filtered).parameters.items():
        if name == "user_id":
            continue
        default = param.default if param.default is not inspect.Parameter.empty else None
        args[name] = filters.get(name, default)
    if args.get("include_duplicates") is None:
        args["include_duplicates"] = False
    if isinstance(args.get("posted_after"), str):
        args["posted_after"] = date.fromisoformat(args["posted_after"])
    return _filtered(user_id, **args)


async def newest_job_id(db: AsyncSession, user_id: int) -> int:
    return int(await db.scalar(select(func.max(JobPosting.id)).where(JobPosting.user_id == user_id)) or 0)


async def saved_search_alerts(db: AsyncSession, settings: Settings, user_id: int, today: date) -> int:
    searches = (await db.scalars(select(SavedSearch).where(
        SavedSearch.user_id == user_id, SavedSearch.notify.is_(True),
        or_(SavedSearch.notified_on.is_(None), SavedSearch.notified_on < today)))).all()
    sent = 0
    newest = await newest_job_id(db, user_id)
    for search in searches:
        query = matching(user_id, search.filters).where(JobPosting.id > search.seen_job_id)
        rows = (await db.execute(query.order_by(JobPosting.id.desc()).limit(ALERT_JOBS + 1))).all()
        if rows:
            lines = [f"- {job.title} at {job.company}" + (f" ({job.location})" if job.location else "")
                     + f"\n  {_link(settings, job.id)}" for job, *_ in rows[:ALERT_JOBS]]
            more = " (and more)" if len(rows) > ALERT_JOBS else ""
            body = "\n".join([f"New jobs for your saved search \"{search.name}\"{more}:", "", *lines, "",
                              "Turn these emails off on the Jobs page, under saved searches."])
            await enqueue(db, user_id, "saved_search", f"saved-search-{search.id}-{today}",
                          f"New jobs: {search.name}", body)
            search.notified_on = today
            sent += 1
        search.seen_job_id = max(search.seen_job_id, newest)
    return sent


# ---------------------------------------------------------------- the scheduled task


async def run(urt: Any) -> str:
    async with urt.sessionmaker() as db:
        policy = (await get_policy_state(db, urt.user_id)).policy
        now = utcnow()
        today = now.astimezone(ZoneInfo(policy.timezone)).date()
        reminded = await follow_ups(db, urt.settings, urt.user_id, policy.follow_up_days, now)
        deadlines = await offer_deadlines(db, urt.settings, urt.user_id, today)
        alerts = await saved_search_alerts(db, urt.settings, urt.user_id, today)
        await db.commit()
    return f"{reminded} follow-ups, {deadlines} offer deadlines, {alerts} saved-search emails"
