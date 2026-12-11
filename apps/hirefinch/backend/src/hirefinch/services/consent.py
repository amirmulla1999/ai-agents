"""Consent per purpose of processing (DPDP Act 2023 s.6, GDPR art. 7).

Using HireFinch at all rests on the terms and privacy notice accepted at sign-up (``service``); taking that
back means deleting the account. The optional purposes below are asked for separately, can be refused
without losing the service, and can be withdrawn as easily as they were given:

- ``ai``: personal data leaves HireFinch for the AI provider the person set up. Without it no AI call is
  made for them (``runtime.for_user`` gets no provider).
- ``self_id``: equal-opportunity answers and date of birth are kept and used on application forms. Without
  it they are not stored or used; withdrawing erases them.

A purpose with no row has not been answered yet: it counts as refused, and the web app asks once.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import UserConsent, utcnow
from ..errors import ServiceError
from .audit import record

# Bump when the privacy notice changes what is asked here; answers keep the version they were given under.
NOTICE_VERSION = "2026-12-12"
SOURCES = frozenset({"signup", "prompt", "settings"})


@dataclass(frozen=True)
class Purpose:
    key: str
    title: str
    text: str
    without: str  # what happens when it is refused or withdrawn
    required: bool = False


PURPOSES: dict[str, Purpose] = {p.key: p for p in (
    Purpose("service", "Using HireFinch",
            "Keep your account, resumes, preferences and job search, and send applications and emails only "
            "when you approve them or have switched automation on, as described in the privacy notice.",
            "To take this back, delete your account (Account → Delete account).", required=True),
    Purpose("ai", "AI help with your search",
            "Send your resume, profile and the job descriptions you look at to the AI provider you set up, to "
            "score matches, tailor resumes and cover letters, draft emails and answer form questions. The "
            "provider handles it under its own terms.",
            "HireFinch uses its built-in rules only: no tailoring, drafting or AI answers. Text already sent "
            "cannot be recalled from the provider."),
    Purpose("self_id", "Equal-opportunity answers",
            "Keep the gender, pronouns, ethnicity, disability, veteran status and date of birth you enter under "
            "Profile → Self-identification, and use them to answer those questions on application forms.",
            "Those answers are deleted and every form leaves the questions for you to answer yourself."),
)}
OPTIONAL = tuple(k for k, p in PURPOSES.items() if not p.required)


async def answers(db: AsyncSession, user_id: int) -> dict[str, UserConsent]:
    rows = await db.scalars(select(UserConsent).where(UserConsent.user_id == user_id))
    return {r.purpose: r for r in rows}


async def allowed(db: AsyncSession, user_id: int, purpose: str) -> bool:
    if PURPOSES[purpose].required:
        return True
    row = await db.scalar(select(UserConsent).where(UserConsent.user_id == user_id, UserConsent.purpose == purpose))
    return bool(row and row.granted)


async def decide(db: AsyncSession, user_id: int, purpose: str, granted: bool, *, source: str) -> UserConsent:
    """Record an answer. Refusing or withdrawing ``self_id`` erases the stored answers it covers."""
    p = PURPOSES.get(purpose)
    if p is None:
        raise ServiceError("unknown_purpose", f"unknown purpose: {purpose}", 404)
    if p.required:
        raise ServiceError("required_purpose", "this one is the service itself: delete the account to end it", 409)
    if source not in SOURCES:
        raise ValueError(source)
    row = await db.scalar(select(UserConsent).where(UserConsent.user_id == user_id, UserConsent.purpose == purpose))
    changed = row is None or row.granted != granted
    if row is None:
        row = UserConsent(user_id=user_id, purpose=purpose)
        db.add(row)
    row.granted, row.notice_version, row.source, row.decided_at = granted, NOTICE_VERSION, source, utcnow()
    if purpose == "self_id" and not granted:
        await _erase_self_identification(db, user_id)
    await db.flush()
    if changed:
        verb = "given" if granted else "refused or withdrawn"
        await record(db, user_id, f"consent.{'granted' if granted else 'withdrawn'}", f"{p.title}: consent {verb}",
                     actor="user", details={"purpose": purpose, "notice_version": NOTICE_VERSION, "source": source})
    return row


async def record_signup(db: AsyncSession, user_id: int, choices: dict[str, bool]) -> None:
    """Answers ticked on the sign-up form. The required purpose is ``AppUser.consent_at``; purposes left out
    stay unanswered so the web app asks later."""
    for purpose, granted in choices.items():
        if purpose in OPTIONAL:
            await decide(db, user_id, purpose, bool(granted), source="signup")


async def _erase_self_identification(db: AsyncSession, user_id: int) -> None:
    from ..domain import SelfIdentification
    from .settings_store import get_profile, save_profile

    profile = await get_profile(db, user_id)
    if profile.self_identification != SelfIdentification():
        await save_profile(db, user_id, profile.model_copy(update={"self_identification": SelfIdentification()}),
                           checked=True)
        await record(db, user_id, "consent.erased", "equal-opportunity answers deleted", actor="system")


async def usable_profile(db: AsyncSession, user_id: int):
    """The profile as it may be used on forms: without equal-opportunity answers unless ``self_id`` is
    allowed (answers stored before consent was asked for stay unused until the person agrees)."""
    from ..domain import SelfIdentification
    from .settings_store import get_profile

    profile = await get_profile(db, user_id)
    if profile.self_identification != SelfIdentification() and not await allowed(db, user_id, "self_id"):
        profile = profile.model_copy(update={"self_identification": SelfIdentification()})
    return profile
