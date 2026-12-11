"""Find a company's job board from its name or careers link, so it can be added as a source.

Greenhouse, Lever, Ashby and SmartRecruiters publish each employer's openings through an official,
public API keyed by a board id ("stripe", "cred"). A company name is turned into a few likely ids and
each system is asked whether that board exists: a handful of small read-only requests, nothing else.
A careers link on one of those systems names its board directly.

When that finds nothing, ``search`` looks at the company's own website (the link given, or
``<name>.com`` / ``<name>.in``): its home page and careers page, honouring robots.txt. Links there
show which hiring system the company uses. A supported board is then probed as above; a page with
schema.org ``JobPosting`` data can be followed as a career page; any other known system (Workday,
Oracle, Darwinbox, ...) is named, so the person knows why and what to do instead.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from ..net import MAX_BOARD_BYTES, BlockedURL, FetchError, SafeFetcher
from ..connectors.web import job_postings_from_html

KINDS = ("greenhouse", "lever", "ashby", "smartrecruiters")
_HOSTS = {"boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com", "api.smartrecruiters.com"}
_LINK_HOSTS = {
    "boards.greenhouse.io": "greenhouse", "job-boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever", "jobs.ashbyhq.com": "ashby",
    "jobs.smartrecruiters.com": "smartrecruiters", "careers.smartrecruiters.com": "smartrecruiters",
}
_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,80}")
# Words companies drop from their board id ("Razorpay Software Pvt Ltd" -> "razorpay").
_SUFFIXES = re.compile(r"\b(pvt|private|ltd|limited|inc|llc|llp|corp|corporation|co|technologies|technology|"
                       r"solutions|software|labs|india|group|the)\b")
_INDIA = ("india", "bengaluru", "bangalore", "mumbai", "pune", "hyderabad", "chennai", "gurgaon", "gurugram",
          "noida", "delhi", "kolkata", "ahmedabad", "kochi", "remote - in", "remote, in")


@dataclass
class Board:
    kind: str
    token: str
    company: str
    jobs: int
    india_jobs: int | None  # None when the system's summary does not list locations


def _india(locations: list[str]) -> int:
    return sum(1 for loc in locations if any(w in (loc or "").lower() for w in _INDIA))


def candidates(query: str) -> tuple[list[str], str | None]:
    """Likely board ids for a name, or the one board a careers link names (then its system too)."""
    text = query.strip()
    if "://" in text or text.split("/")[0].count(".") >= 1:
        parts = urlsplit(text if "://" in text else "https://" + text)
        kind = _LINK_HOSTS.get((parts.hostname or "").lower())
        path = [p for p in parts.path.split("/") if p]
        if kind and path and _TOKEN.fullmatch(path[0]):
            return [path[0]], kind
        # Any other link or a name like "Booking.com": search by the site's name.
        host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("careers.").removeprefix("jobs.")
        text = host.split(".")[0] if host else text
    words = re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split()
    core = _SUFFIXES.sub(" ", " ".join(words)).split() or words
    out: list[str] = []
    for c in ("".join(core), "-".join(core), "".join(words), core[0] if core else ""):
        if c and _TOKEN.fullmatch(c) and c not in out:
            out.append(c)
    return out[:3], None


async def _probe(fetcher: SafeFetcher, kind: str, token: str) -> Board | None:
    try:
        if kind == "greenhouse":
            r = await fetcher.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", max_bytes=MAX_BOARD_BYTES)
            if r.status_code != 200:
                return None
            jobs = r.json().get("jobs") or []
            name = (jobs[0].get("company_name") if jobs else None) or token
            about = await fetcher.get(f"https://boards-api.greenhouse.io/v1/boards/{token}")
            if about.status_code == 200:
                name = about.json().get("name") or name
            return Board(kind, token, name, len(jobs), _india([(j.get("location") or {}).get("name", "") for j in jobs]))
        if kind == "lever":
            r = await fetcher.get(f"https://api.lever.co/v0/postings/{token}", params={"mode": "json"}, max_bytes=MAX_BOARD_BYTES)
            if r.status_code != 200 or not isinstance(r.json(), list):
                return None
            jobs = r.json()
            return Board(kind, token, token, len(jobs), _india([(j.get("categories") or {}).get("location", "") for j in jobs]))
        if kind == "ashby":
            r = await fetcher.get(f"https://api.ashbyhq.com/posting-api/job-board/{token}", max_bytes=MAX_BOARD_BYTES)
            if r.status_code != 200:
                return None
            jobs = r.json().get("jobs") or []
            places = [" ".join([j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []])
                      for j in jobs]
            return Board(kind, token, token, len(jobs), _india(places))
        r = await fetcher.get(f"https://api.smartrecruiters.com/v1/companies/{token}/postings", params={"limit": "100"})
        if r.status_code != 200:
            return None
        body: dict[str, Any] = r.json()
        total = int(body.get("totalFound") or 0)
        if not total:
            return None  # SmartRecruiters answers every name; no postings means no board
        postings = body.get("content") or []
        name = ((postings[0].get("company") or {}).get("name") if postings else None) or token
        india = sum(1 for p in postings if ((p.get("location") or {}).get("country") or "").lower() == "in")
        return Board(kind, token, name, total, india if total <= len(postings) else None)
    except (FetchError, ValueError, AttributeError):
        return None  # unreachable, not JSON or an unexpected shape: treated as not found


async def find(fetcher: SafeFetcher, query: str) -> list[dict]:
    tokens, only = candidates(query)
    f = fetcher.with_hosts(_HOSTS)
    probes = [_probe(f, kind, token) for token in tokens for kind in ((only,) if only else KINDS)]
    found = [b for b in await asyncio.gather(*probes) if b is not None]
    # A name typed by the person reads better than a lowercase id when the API gives no display name.
    pretty = " ".join(w.capitalize() if w.islower() else w for w in query.split()) if not only else None
    for b in found:
        if b.company == b.token:
            b.company = pretty or b.token.replace("-", " ").title()
    return [asdict(b) for b in sorted(found, key=lambda b: (-(b.india_jobs or 0), -b.jobs))]


# ---------------------------------------------------------------- the company's own website

# Hiring systems recognised from links on a company's site: (host pattern, name, source kind or None).
# None = known, but HireFinch cannot read it yet.
SYSTEMS: tuple[tuple[re.Pattern[str], str, str | None], ...] = tuple((re.compile(p), name, kind) for p, name, kind in (
    (r"(^|\.)greenhouse\.io$", "Greenhouse", "greenhouse"),
    (r"^jobs\.lever\.co$", "Lever", "lever"),
    (r"^jobs\.ashbyhq\.com$", "Ashby", "ashby"),
    (r"^(jobs|careers)\.smartrecruiters\.com$", "SmartRecruiters", "smartrecruiters"),
    (r"(^|\.)(myworkdayjobs|myworkdaysite)\.com$", "Workday", None),
    (r"\.oraclecloud\.com$", "Oracle Cloud HCM", None),
    (r"(^|\.)taleo\.net$", "Oracle Taleo", None),
    (r"(^|\.)icims\.com$", "iCIMS", None),
    (r"(^|\.)(successfactors\.(com|eu)|jobs\.sap\.com)$", "SAP SuccessFactors", None),
    (r"(^|\.)darwinbox\.(in|com)$", "Darwinbox", None),
    (r"(^|\.)keka\.com$", "Keka", None),
    (r"(^|\.)zohorecruit\.(com|in|eu)$", "Zoho Recruit", None),
    (r"(^|\.)freshteam\.com$", "Freshteam", None),
    (r"(^|\.)workable\.com$", "Workable", None),
    (r"(^|\.)recruitee\.com$", "Recruitee", None),
    (r"(^|\.)personio\.(de|com)$", "Personio", None),
    (r"(^|\.)breezy\.hr$", "Breezy HR", None),
    (r"(^|\.)bamboohr\.com$", "BambooHR", None),
    (r"(^|\.)jobvite\.com$", "Jobvite", None),
    (r"(^|\.)teamtailor\.com$", "Teamtailor", None),
))
_URL = re.compile(r"""https?://[^\s"'<>\\)]+""", re.I)
_HREF = re.compile(r"""href\s*=\s*["']([^"'#]+)["']""", re.I)
_CAREERS = re.compile(r"career|jobs?\b|join[-_ ]?us|work[-_ ]with[-_ ]us|opportunit|vacanc|openings", re.I)
_LINKEDIN = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/[A-Za-z0-9_.%-]+/?", re.I)
DISCOVERY_SECONDS = 30.0
PAGE_SECONDS = 8.0
MAX_PAGE_BYTES = 3 * 1024 * 1024


def system_for(url: str) -> tuple[str, str | None] | None:
    host = (urlsplit(url).hostname or "").lower()
    for pattern, name, kind in SYSTEMS:
        if pattern.search(host):
            return name, kind
    return None


def board_from_link(url: str) -> tuple[str, str] | None:
    """(kind, token) for a link to a board HireFinch reads, including Greenhouse's embed links."""
    found = system_for(url)
    if not found or not found[1]:
        return None
    parts = urlsplit(url)
    path = [p for p in parts.path.split("/") if p]
    token = None
    if found[1] == "greenhouse":
        token = (parse_qs(parts.query).get("for") or [None])[0]
        if not token and path[:2] == ["v1", "boards"] and len(path) > 2:
            token = path[2]
        if not token and path and path[0] not in ("embed", "v1"):
            token = path[0]
    elif path:
        token = path[0]
    return (found[1], token) if token and _TOKEN.fullmatch(token) else None


@dataclass
class Discovery:
    site: str  # the page that answered first
    boards: list[tuple[str, str]] = field(default_factory=list)
    systems: list[dict[str, str]] = field(default_factory=list)  # {"system", "url"}
    career_page: dict[str, Any] | None = None  # {"url", "jobs"}: schema.org JobPosting data found
    linkedin: str | None = None
    blocked: bool = False  # the site turned the visit away (bot protection): nothing could be read


def _site_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for prefix in ("www.", "careers.", "jobs.", "career."):
        host = host.removeprefix(prefix)
    return host


def _scan(html: str, page: str, out: Discovery) -> None:
    for raw in set(_URL.findall(html)) | {urljoin(page, h) for h in _HREF.findall(html)}:
        url = raw.rstrip(".,;")
        if (board := board_from_link(url)) and board not in out.boards:
            out.boards.append(board)
        elif (found := system_for(url)) and found[1] is None and found[0] not in {s["system"] for s in out.systems}:
            out.systems.append({"system": found[0], "url": urlsplit(url)._replace(query="", fragment="").geturl()})
    if out.linkedin is None and (m := _LINKEDIN.search(html)):
        out.linkedin = m.group(0)
    postings = job_postings_from_html(html)
    if postings and (out.career_page is None or len(postings) > out.career_page["jobs"]):
        out.career_page = {"url": page, "jobs": len(postings)}


def _careers_links(html: str, page: str, domains: set[str]) -> list[str]:
    links: list[str] = []
    for href in _HREF.findall(html):
        url = urljoin(page, href.strip())
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        same_site = any(host == d or host.endswith("." + d) for d in domains)
        # Another domain only when the link plainly is a careers site (a parent company's careers page).
        if parts.scheme != "https" or not (same_site or re.search(r"career", host + parts.path, re.I)):
            continue
        if not same_site and (system_for(url) or _LINKEDIN.match(url) or "." not in host):
            continue  # hiring systems are read by _scan; social sites are not careers sites
        if _CAREERS.search(parts.path + " " + host.split(".")[0]) and url not in links and url.rstrip("/") != page.rstrip("/"):
            links.append(url)
    return sorted(links, key=lambda u: (0 if "career" in u.lower() else 1, len(u)))[:2]


class _Site:
    """Fetches pages of one company's site. A redirect to the company's other domain (careers.jpmorgan.com
    -> jpmorganchase.com) is followed once; every fetch keeps the fetcher's https, public-address,
    size and robots.txt rules."""

    def __init__(self, fetcher: SafeFetcher, start: str) -> None:
        self.domains = {_site_of(start)}
        self.fetcher = fetcher.with_hosts(set(self.domains))
        self.fetcher.max_retries = 0  # a guessed site that does not exist should fail fast
        self.status: int | None = None

    async def load(self, url: str, *, hops: int = 1) -> str | None:
        try:
            async with asyncio.timeout(PAGE_SECONDS):
                r = await self.fetcher.get(url, accept="text/html", respect_robots=True, max_bytes=MAX_PAGE_BYTES)
        except BlockedURL as exc:
            host = getattr(exc, "host", None)
            if hops and host and "." in host:
                self.domains.add(_site_of("https://" + host))
                self.fetcher = self.fetcher.with_hosts({_site_of("https://" + host)})
                return await self.load(url, hops=hops - 1)
            return None
        except (FetchError, TimeoutError):
            return None
        self.status = r.status_code
        return r.text if r.status_code < 400 else None


async def discover(fetcher: SafeFetcher, start: str) -> Discovery | None:
    """Reads the start page and up to two careers pages on the same site. None when the site does not answer."""
    if "." not in _site_of(start):
        return None
    site = _Site(fetcher, start)
    home = await site.load(start)
    if home is None:
        return Discovery(site=start, blocked=True) if site.status in (401, 403, 429, 503) else None
    out = Discovery(site=start)
    _scan(home, start, out)
    if not out.boards and not out.systems and not out.career_page:
        for url in _careers_links(home, start, site.domains) or [f"https://{_site_of(start)}/careers"]:
            if (page := await site.load(url)) is not None:
                _scan(page, url, out)
                if out.boards or out.systems or out.career_page:
                    break
    return out


def _start_pages(query: str, tokens: list[str]) -> list[str]:
    text = query.strip()
    if "://" in text or text.split("/")[0].count(".") >= 1:
        url = text if "://" in text else "https://" + text
        return [url] if urlsplit(url).scheme == "https" else []
    return [f"https://{t}.{tld}" for t in tokens[:1] for tld in ("com", "in")]


async def search(fetcher: SafeFetcher, query: str) -> dict[str, Any]:
    """``find``, and when it finds nothing, what the company's own website shows (see the module docstring)."""
    results = await find(fetcher, query)
    tokens, only = candidates(query)
    hints: list[dict[str, Any]] = []
    site = None
    pasted = _start_pages(query, tokens) if ("://" in query or "." in query.split("/")[0]) else []
    if pasted and (found := system_for(pasted[0])) and found[1] is None:
        # A link straight to a system HireFinch cannot read: say so without fetching anything.
        return {"results": results, "hints": [{"type": "unsupported", "system": found[0], "url": pasted[0]}], "site": None}
    if not results and not only:
        disc = None
        try:
            async with asyncio.timeout(DISCOVERY_SECONDS):
                for start in _start_pages(query, tokens):
                    if (disc := await discover(fetcher, start)) is not None:
                        break
        except TimeoutError:
            disc = None
        if disc is not None:
            site = disc.site
            f = fetcher.with_hosts(_HOSTS)
            boards = [b for b in await asyncio.gather(*(_probe(f, k, t) for k, t in disc.boards[:4])) if b is not None]
            pretty = " ".join(w.capitalize() if w.islower() else w for w in query.split()) if not pasted else None
            for b in boards:
                if b.company == b.token:
                    b.company = pretty or b.token.replace("-", " ").title()
            results = [asdict(b) for b in sorted(boards, key=lambda b: (-(b.india_jobs or 0), -b.jobs))]
            if disc.career_page and not results:
                hints.append({"type": "career_page", **disc.career_page})
            if not results:
                hints.extend({"type": "unsupported", **s} for s in disc.systems)
            if not results and not hints and disc.blocked:
                hints.append({"type": "blocked", "url": disc.site})
            if not results and not hints and disc.linkedin:
                hints.append({"type": "linkedin", "url": disc.linkedin})
    return {"results": results, "hints": hints, "site": site}
