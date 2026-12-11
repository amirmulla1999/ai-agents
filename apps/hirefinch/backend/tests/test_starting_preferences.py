"""New accounts start from neutral preferences; target roles come from the first resume until you set your own."""

from __future__ import annotations

from sqlalchemy import select

from hirefinch.db import UserProfile
from hirefinch.domain import Preferences, starter_preferences
from hirefinch.jobs.matching import _location_ok
from hirefinch.services import settings_store as store
from hirefinch.services.resumes import store_master


async def test_a_new_account_has_no_roles_cities_or_pay_floor(urt):
    async with urt.sessionmaker() as db:
        prefs = await store.get_preferences(db, urt.user_id)
    assert prefs.target_roles == [] and prefs.preferred_locations == []
    assert prefs.min_compensation_lpa is None and prefs.target_compensation_lpa is None
    assert not prefs.onsite_only_in_preferred_locations and prefs.max_posting_age_days == 7


async def test_the_first_resume_supplies_target_roles(urt, resume_docx):
    async with urt.sessionmaker() as db:
        await store_master(db, urt.settings, urt.user_id, resume_docx, "cv.docx")
        await db.commit()
        roles = (await store.get_preferences(db, urt.user_id)).target_roles
    assert roles and all(len(r) <= 80 for r in roles) and len(roles) == len({r.lower() for r in roles})


async def test_roles_you_set_are_never_replaced(urt, resume_docx):
    async with urt.sessionmaker() as db:
        mine = starter_preferences().model_copy(update={"target_roles": ["Data Engineer"]})
        await store.save_preferences(db, urt.user_id, Preferences.model_validate(mine.model_dump(mode="json")))
        await store_master(db, urt.settings, urt.user_id, resume_docx, "cv.docx")
        await db.commit()
        assert (await store.get_preferences(db, urt.user_id)).target_roles == ["Data Engineer"]


async def test_an_existing_account_keeps_its_stored_preferences(urt):
    old = Preferences().model_dump(mode="json")  # what accounts were given before
    async with urt.sessionmaker() as db:
        await store.get_preferences(db, urt.user_id)
        row = await db.scalar(select(UserProfile).where(UserProfile.user_id == urt.user_id))
        row.preferences = old
        await db.commit()
    async with urt.sessionmaker() as db:
        assert (await store.get_preferences(db, urt.user_id)).model_dump(mode="json") == old


async def test_old_default_preferences_get_their_own_warning(client, urt):
    async with urt.sessionmaker() as db:
        await store.save_preferences(db, urt.user_id, Preferences())
        await db.commit()
    warnings = [w["message"] for w in (await client.get("/api/dashboard")).json()["warnings"]]
    assert any("still the old starting ones" in w for w in warnings)


def test_no_preferred_places_means_every_place_fits():
    assert _location_ok("Hyderabad, India", []) is True
    assert _location_ok(None, []) is None
    assert _location_ok("Hyderabad, India", ["Pune"]) is False


async def test_job_searches_say_when_there_is_nothing_to_search_for():
    import pytest

    from hirefinch.connectors.aggregators import _queries
    from hirefinch.connectors.base import ConnectorError, SourceContext

    ctx = SourceContext(settings=None, fetcher=None, preferences=starter_preferences(), config={})
    with pytest.raises(ConnectorError, match="no roles to search for"):
        _queries(ctx)
