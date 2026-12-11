"""Find a company's job board by name or careers link, and follow it."""

from __future__ import annotations

import httpx

from hirefinch.net import SafeFetcher
from hirefinch.services import company_finder


async def public(host: str) -> list[str]:
    return ["93.184.216.34"]


def fetcher(handler) -> SafeFetcher:
    return SafeFetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), allowed_hosts=frozenset(),
                       user_agent="t", min_interval=0, resolver=public, max_retries=0)


def test_names_and_links_become_board_ids():
    assert company_finder.candidates("Razorpay Software Pvt Ltd")[0][0] == "razorpay"
    assert "observe-ai" in company_finder.candidates("Observe AI")[0]
    assert company_finder.candidates("https://jobs.lever.co/cred/abc-123") == (["cred"], "lever")
    assert company_finder.candidates("boards.greenhouse.io/stripe") == (["stripe"], "greenhouse")
    assert company_finder.candidates("Booking.com")[0][0] == "booking"  # a site name, not a board link


async def test_finds_the_boards_that_exist_and_counts_india_jobs():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        path = request.url.path
        if path == "/v1/boards/acme/jobs":
            return httpx.Response(200, json={"jobs": [{"company_name": "Acme", "location": {"name": "Bengaluru, India"}},
                                                      {"company_name": "Acme", "location": {"name": "London"}}]})
        if path == "/v1/boards/acme":
            return httpx.Response(200, json={"name": "Acme Corp"})
        if path == "/v1/companies/acme/postings":
            return httpx.Response(200, json={"totalFound": 0, "content": []})  # answers for any name
        return httpx.Response(404, json={})

    results = await company_finder.find(fetcher(handler), "Acme")
    assert results == [{"kind": "greenhouse", "token": "acme", "company": "Acme Corp", "jobs": 2, "india_jobs": 1}]
    assert {"boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com", "api.smartrecruiters.com"} <= set(seen)


async def test_add_a_found_company_to_a_source(client):
    r = await client.post("/api/sources/lever/boards", json={"token": "cred", "company": "CRED"})
    assert r.status_code == 200, r.text
    lever = next(s for s in r.json() if s["key"] == "lever")
    assert lever["enabled"] and {"token": "cred", "company": "CRED"} in lever["config"]["boards"]
    again = await client.post("/api/sources/lever/boards", json={"token": "CRED", "company": "CRED"})
    assert [b["token"].lower() for b in next(s for s in again.json() if s["key"] == "lever")["config"]["boards"]].count("cred") == 1
    bad = await client.post("/api/sources/lever/boards", json={"token": "no spaces allowed", "company": "X"})
    assert bad.status_code == 422
    assert (await client.post("/api/sources/jooble/boards", json={"token": "x", "company": "X"})).status_code == 400


# ---------------------------------------------------------------- the company's own website

JSONLD = ('<script type="application/ld+json">{"@context": "https://schema.org", "@type": "JobPosting", '
          '"title": "Backend Engineer", "description": "Python", "datePosted": "2026-12-01", '
          '"hiringOrganization": {"name": "Globex"}, "jobLocation": {"address": {"addressLocality": "Pune"}}}</script>')


def site(pages: dict[str, tuple[int, str]], seen: list[str] | None = None):
    """A fake web: ATS APIs answer "no such board" unless listed; robots.txt is absent everywhere."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        if seen is not None:
            seen.append(url)
        if url.endswith("/robots.txt"):
            return httpx.Response(404)
        if url in pages:
            status, body = pages[url]
            if status in (301, 302):
                return httpx.Response(status, headers={"location": body})
            return httpx.Response(status, text=body, headers={"content-type": "text/html"})
        if request.url.host == "api.smartrecruiters.com":
            return httpx.Response(200, json={"totalFound": 0, "content": []})
        return httpx.Response(404, json={})
    return fetcher(handler)


async def test_website_leads_to_a_board_with_an_unguessable_id():
    pages = {
        "https://initech.com": (200, '<a href="/about">About</a> <a href="/company/careers">Careers</a>'),
        "https://initech.com/company/careers": (200, '<iframe src="https://boards.greenhouse.io/embed/job_board?for=initechsoftwarepvtltd"></iframe>'),
        "https://boards-api.greenhouse.io/v1/boards/initechsoftwarepvtltd/jobs": (200, '{"jobs": [{"location": {"name": "Pune, India"}}]}'),
    }
    f = site(pages)
    found = await company_finder.search(f, "Initech")
    assert found["results"] == [{"kind": "greenhouse", "token": "initechsoftwarepvtltd", "company": "Initech", "jobs": 1,
                                 "india_jobs": 1}]
    assert found["site"] == "https://initech.com" and found["hints"] == []


async def test_website_names_systems_it_cannot_read_and_follows_a_parent_careers_site():
    pages = {
        "https://umbrella.com": (200, '<a href="https://www.umbrellagroup.com/careers">Careers</a>'
                                      '<a href="https://www.linkedin.com/company/umbrella/">LinkedIn</a>'),
        "https://www.umbrellagroup.com/careers": (200, '<a href="https://umbrella.wd3.myworkdayjobs.com/External?q=x">Jobs</a>'),
    }
    found = await company_finder.search(site(pages), "Umbrella")
    assert found["results"] == []
    assert found["hints"] == [{"type": "unsupported", "system": "Workday", "url": "https://umbrella.wd3.myworkdayjobs.com/External"}]


async def test_career_page_with_job_data_blocked_sites_and_linkedin_only():
    pages = {"https://globex.in": (200, '<a href="/careers">Join us</a>'), "https://globex.in/careers": (200, JSONLD)}
    found = await company_finder.search(site(pages), "Globex")  # globex.com does not answer, globex.in does
    assert found["hints"] == [{"type": "career_page", "url": "https://globex.in/careers", "jobs": 1}]

    blocked = await company_finder.search(site({"https://hooli.com": (403, "Access denied")}), "Hooli")
    assert blocked["hints"] == [{"type": "blocked", "url": "https://hooli.com"}]

    social = {"https://piedpiper.com": (200, '<a href="https://in.linkedin.com/company/pied-piper">LinkedIn</a>')}
    assert (await company_finder.search(site(social), "Pied Piper"))["hints"][0]["type"] == "linkedin"

    assert await company_finder.search(site({}), "Nowhere Inc") == {"results": [], "hints": [], "site": None}


async def test_a_link_to_an_unreadable_system_is_named_without_fetching_it():
    seen: list[str] = []
    found = await company_finder.search(site({}, seen), "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001")
    assert found["hints"][0] == {"type": "unsupported", "system": "Oracle Cloud HCM",
                                 "url": "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001"}
    assert not any("oraclecloud" in u for u in seen)


async def test_discovery_keeps_the_fetchers_safety_rules():
    # A page on the company's site pointing at a private address, plain http, or a non-careers domain is not followed.
    def private(host: str) -> list[str]:
        return ["10.0.0.5"] if host == "intranet.initech.com" else ["93.184.216.34"]

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if str(request.url) == "https://initech.com":
            return httpx.Response(200, text='<a href="https://intranet.initech.com/careers">Careers</a>'
                                             '<a href="http://initech.com/jobs">Jobs</a><a href="https://evil.example/shop">Shop</a>')
        return httpx.Response(404, json={})

    async def resolver(host: str) -> list[str]:
        return private(host)

    f = SafeFetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), allowed_hosts=frozenset(),
                    user_agent="t", min_interval=0, resolver=resolver, max_retries=0)
    found = await company_finder.search(f, "Initech")
    assert found["results"] == [] and found["hints"] == []
    assert not any("intranet" in u or u.startswith("http://") or "evil.example" in u for u in seen)


async def test_follow_a_career_page(client):
    r = await client.post("/api/sources/career_page/pages", json={"url": "https://globex.in/careers"})
    assert r.status_code == 200, r.text
    page = next(s for s in r.json() if s["key"] == "career_page")
    assert page["enabled"] and page["config"]["pages"] == ["https://globex.in/careers"]
    again = await client.post("/api/sources/career_page/pages", json={"url": "https://globex.in/careers"})
    assert next(s for s in again.json() if s["key"] == "career_page")["config"]["pages"] == ["https://globex.in/careers"]
    assert (await client.post("/api/sources/career_page/pages", json={"url": "http://globex.in/careers"})).status_code == 422
