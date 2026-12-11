"""Region search: country filters, city aliases, metros and remote-anywhere jobs."""

from __future__ import annotations

import pytest

from hirefinch import geo
from hirefinch.jobs.matching import _location_ok


@pytest.mark.parametrize("location,codes", [
    ("Bengaluru, Karnataka, India", ["IN"]), ("Gurgaon / Noida", ["IN"]), ("Remote - US", ["US"]),
    ("London, U.K.", ["GB"]), ("Business Bay, Dubai", ["AE"]), ("Remote", []), ("Pune or London", ["IN", "GB"]),
    ("Austin, TX, United States", ["US"]), ("Business Analyst hub", []),
])
def test_countries_of(location, codes):
    assert geo.countries_of(location) == codes


def test_place_terms_cover_aliases_metros_and_countries():
    assert set(geo.place_terms("Bangalore")) == {"bangalore", "bengaluru"}
    assert {"gurugram", "noida", "faridabad"} <= set(geo.place_terms("Delhi NCR"))
    assert "pune" in geo.place_terms("India") and "pune" in geo.place_terms("IN")
    assert "in" not in geo.place_terms("in") and "us" not in geo.place_terms("IN")


def test_preferences_match_aliases_metros_and_countries():
    assert _location_ok("Bengaluru, Karnataka", ["Bangalore"])
    assert _location_ok("Sector 62, Noida", ["Delhi NCR"])
    assert _location_ok("Hyderabad, Telangana", ["India"])
    assert not _location_ok("London, UK", ["India"])


def test_worldwide_remote():
    assert geo.is_worldwide("Remote", "remote") and geo.is_worldwide("Anywhere (Remote)", "remote")
    assert geo.is_worldwide(None, "remote")
    assert not geo.is_worldwide("Remote - US", "remote")


async def test_jobs_api_filters_by_country_and_lists_regions(client):
    for title, location, mode in [("A", "Bengaluru, Karnataka", "onsite"), ("B", "Gurgaon", "hybrid"),
                                  ("C", "Remote - US", "remote"), ("D", "Remote", "remote"), ("E", "London, UK", "onsite")]:
        r = await client.post("/api/jobs/import", json={
            "title": f"Engineer {title}", "company": f"Company {title}", "location": location, "work_mode": mode,
            "url": f"https://careers.example.com/jobs/{title}",
            "description": "Build backend services in Python and SQL. 2+ years of experience."})
        assert r.status_code == 201, r.text

    async def titles(**params):
        r = await client.get("/api/jobs", params={**params, "include_duplicates": "true"})
        assert r.status_code == 200, r.text
        return sorted(i["title"].split()[-1] for i in r.json()["items"])

    assert await titles(country="IN") == ["A", "B"]
    assert await titles(country="IN", include_remote="true") == ["A", "B", "D"]
    assert await titles(country="REMOTE") == ["D"]
    assert await titles(country="US") == ["C"]
    assert await titles(location="Bangalore") == ["A"]
    assert await titles(location="Delhi NCR") == ["B"]
    assert await titles(location="India") == ["A", "B"]
    r = await client.get("/api/jobs/regions")
    regions = {x["code"]: x["count"] for x in r.json()["regions"]}
    assert regions == {"IN": 2, "US": 1, "GB": 1, "REMOTE": 1}
    assert (await client.get("/api/jobs", params={"country": "india"})).status_code == 422
