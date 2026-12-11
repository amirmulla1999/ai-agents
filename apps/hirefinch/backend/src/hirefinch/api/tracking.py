"""Saved searches, follow-up reminders and offers: keeping track of a search after the applications go out."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..db import FollowUp, JobOffer, JobPosting, JobStatus, SavedSearch, utcnow
from ..errors import ServiceError
from ..services import reminders
from ..workflow.states import TransitionError, transition
from .deps import DB, CurrentUser, get_owned, iso

router = APIRouter(prefix="/api", tags=["tracking"])

MAX_SAVED_SEARCHES = 20

# ---------------------------------------------------------------- saved searches


class SearchFilters(BaseModel):
    """The Jobs page filters, checked as the list endpoint checks them."""

    model_config = ConfigDict(extra="forbid")
    q: str | None = Field(None, max_length=120)
    company: str | None = Field(None, max_length=100)
    title: str | None = Field(None, max_length=100)
    location: str | None = Field(None, max_length=80)
    work_mode: Literal["remote", "hybrid", "onsite"] | None = None
    min_score: float | None = Field(None, ge=0, le=100)
    max_score: float | None = Field(None, ge=0, le=100)
    min_salary: float | None = Field(None, ge=0, le=500)
    max_experience: float | None = Field(None, ge=0, le=40)
    source: str | None = Field(None, max_length=40)
    status: str | None = Field(None, max_length=400)
    posted_after: date | None = None
    include_duplicates: bool = False
    country: str | None = Field(None, pattern="^([A-Z]{2}|REMOTE)$")
    include_remote: bool = False


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class SavedSearchIn(BaseModel):
    name: Name
    filters: SearchFilters
    notify: bool = False


class SavedSearchPatch(BaseModel):
    name: Name | None = None
    notify: bool | None = None


def _search_out(s: SavedSearch) -> dict:
    return {"id": s.id, "name": s.name, "filters": s.filters, "notify": s.notify,
            "notified_on": s.notified_on.isoformat() if s.notified_on else None}


@router.get("/saved-searches")
async def list_saved_searches(db: DB, user: CurrentUser) -> list[dict]:
    rows = (await db.scalars(select(SavedSearch).where(SavedSearch.user_id == user.id).order_by(SavedSearch.name))).all()
    return [_search_out(s) for s in rows]


@router.post("/saved-searches", status_code=201)
async def save_search(body: SavedSearchIn, db: DB, user: CurrentUser) -> dict:
    count = await db.scalar(select(func.count()).select_from(SavedSearch).where(SavedSearch.user_id == user.id))
    if count >= MAX_SAVED_SEARCHES:
        raise ServiceError("too_many", f"you can keep up to {MAX_SAVED_SEARCHES} saved searches; delete one first", 409)
    search = SavedSearch(user_id=user.id, name=body.name, notify=body.notify,
                         filters=body.filters.model_dump(mode="json", exclude_defaults=True),
                         seen_job_id=await reminders.newest_job_id(db, user.id))  # alert only on jobs found from now on
    db.add(search)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ServiceError("name_taken", "you already have a saved search with that name", 409) from None
    return _search_out(search)


@router.patch("/saved-searches/{search_id}")
async def update_saved_search(search_id: int, body: SavedSearchPatch, db: DB, user: CurrentUser) -> dict:
    search = await get_owned(db, SavedSearch, search_id, user, "saved search")
    if body.name is not None:
        search.name = body.name
    if body.notify is not None:
        if body.notify and not search.notify:  # alerts start from now, not with everything found meanwhile
            search.seen_job_id = await reminders.newest_job_id(db, user.id)
        search.notify = body.notify
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ServiceError("name_taken", "you already have a saved search with that name", 409) from None
    return _search_out(search)


@router.delete("/saved-searches/{search_id}", status_code=204)
async def delete_saved_search(search_id: int, db: DB, user: CurrentUser) -> None:
    await db.delete(await get_owned(db, SavedSearch, search_id, user, "saved search"))
    await db.commit()


# ---------------------------------------------------------------- follow-ups


class SnoozeBody(BaseModel):
    days: int = Field(3, ge=1, le=30)


@router.get("/follow-ups")
async def list_follow_ups(db: DB, user: CurrentUser) -> list[dict]:
    rows = await reminders.open_follow_ups(db, user.id, utcnow())
    return [{"id": f.id, "job_id": job.id, "title": job.title, "company": job.company, "due_at": iso(f.due_at)}
            for f, job in rows]


@router.post("/follow-ups/{follow_up_id}/snooze")
async def snooze_follow_up(follow_up_id: int, body: SnoozeBody, db: DB, user: CurrentUser) -> dict:
    follow_up = await get_owned(db, FollowUp, follow_up_id, user, "reminder")
    reminders.snooze(follow_up, body.days, utcnow())
    await db.commit()
    return {"due_at": iso(follow_up.due_at)}


@router.post("/follow-ups/{follow_up_id}/dismiss")
async def dismiss_follow_up(follow_up_id: int, db: DB, user: CurrentUser) -> dict:
    follow_up = await get_owned(db, FollowUp, follow_up_id, user, "reminder")
    reminders.dismiss(follow_up, utcnow())
    await db.commit()
    return {"dismissed": True}


# ---------------------------------------------------------------- offers

OFFER_FROM = {JobStatus.APPLIED, JobStatus.RECRUITER_CONTACTED, JobStatus.INTERVIEW_SCHEDULED}


class OfferIn(BaseModel):
    pay: float | None = Field(None, ge=0, le=1e10)
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    period: Literal["year", "month", "hour"] = "year"
    deadline: date | None = None
    notes: str | None = Field(None, max_length=2000)


def _offer_out(offer: JobOffer | None) -> dict | None:
    if offer is None:
        return None
    return {"pay": offer.pay, "currency": offer.currency, "period": offer.period,
            "deadline": offer.deadline.isoformat() if offer.deadline else None, "notes": offer.notes,
            "updated_at": iso(offer.updated_at)}


async def _offer(db, job_id: int) -> JobOffer | None:  # noqa: ANN001
    return await db.scalar(select(JobOffer).where(JobOffer.job_id == job_id))


@router.get("/jobs/{job_id}/offer")
async def get_offer(job_id: int, db: DB, user: CurrentUser) -> dict:
    job = await get_owned(db, JobPosting, job_id, user, "job")
    return {"offer": _offer_out(await _offer(db, job.id)), "status": job.status}


@router.put("/jobs/{job_id}/offer")
async def save_offer(job_id: int, body: OfferIn, db: DB, user: CurrentUser) -> dict:
    """Record or update the offer. A job you applied to (or are interviewing for) moves to Offer."""
    job = await get_owned(db, JobPosting, job_id, user, "job")
    if job.status not in OFFER_FROM | {JobStatus.OFFER, JobStatus.ACCEPTED}:
        raise ServiceError("bad_state", "record an offer once you have applied for this job", 409)
    offer = await _offer(db, job.id)
    if offer is None:
        offer = JobOffer(user_id=user.id, job_id=job.id)
        db.add(offer)
    offer.pay, offer.currency, offer.period = body.pay, body.currency, body.period
    offer.deadline, offer.notes = body.deadline, (body.notes or "").strip() or None
    if job.status in OFFER_FROM:
        try:
            await transition(db, job, JobStatus.OFFER, reason="offer received", actor="user")
        except TransitionError as exc:
            raise ServiceError("bad_state", str(exc), 409) from exc
    await db.commit()
    return {"offer": _offer_out(offer), "status": job.status}
