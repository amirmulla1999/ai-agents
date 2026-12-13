"""Where a job is: country and city names from free-text locations, for region search and matching.

Job sources write locations every way ("Bengaluru, Karnataka, India", "Bangalore", "Remote - US", "Gurgaon /
Noida", "London, UK"). This module knows the names that mean the same place and which country a place is in,
so "India" finds a job in "Pune" and "Bangalore" finds one in "Bengaluru". It is a fixed list, not a geocoder:
a place it does not know is simply "unknown", never guessed.

One normalisation serves everything: lower case, dots removed ("U.S." → "us"), separators turned into
spaces, and the text padded with spaces, so a term matches whole words only (" us " never matches
"business"). Ingest stores its result per job (``locate``: the normalised text, country, city and remote
scope in ``job_posting``), so the SQL filters (``api.jobs``) compare columns instead of re-normalising text.
After a change to the place lists here, run ``hirefinch backfill-places --all --yes`` to re-derive stored jobs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Names that mean the same city. The first name is the one shown.
CITY_ALIASES: tuple[tuple[str, ...], ...] = (
    ("bengaluru", "bangalore"), ("mumbai", "bombay"), ("gurugram", "gurgaon"), ("chennai", "madras"),
    ("kolkata", "calcutta"), ("thiruvananthapuram", "trivandrum"), ("kochi", "cochin"), ("mysuru", "mysore"),
    ("vadodara", "baroda"), ("pune", "poona"), ("puducherry", "pondicherry"), ("visakhapatnam", "vizag"),
    ("mangaluru", "mangalore"), ("belagavi", "belgaum"), ("hubballi", "hubli"), ("prayagraj", "allahabad"),
    ("new delhi", "delhi"), ("navi mumbai", "new mumbai"), ("ho chi minh city", "saigon"),
    ("new york", "nyc", "new york city"), ("san francisco", "sf", "bay area"), ("washington dc", "washington d c"),
)
# A metro area people search for as one place.
METROS: dict[str, tuple[str, ...]] = {
    "delhi ncr": ("delhi", "new delhi", "gurugram", "gurgaon", "noida", "greater noida", "ghaziabad", "faridabad", "ncr"),
    "ncr": ("delhi", "new delhi", "gurugram", "gurgaon", "noida", "greater noida", "ghaziabad", "faridabad", "ncr"),
    "mumbai metropolitan region": ("mumbai", "navi mumbai", "thane", "mmr"),
    "mmr": ("mumbai", "navi mumbai", "thane", "mmr"),
    "bay area": ("san francisco", "bay area", "san jose", "oakland", "palo alto", "mountain view", "sunnyvale",
                 "menlo park", "redwood city", "santa clara"),
}


@dataclass(frozen=True)
class Country:
    code: str
    name: str
    terms: tuple[str, ...]  # whole-word names: the country, its states and main cities


COUNTRIES: tuple[Country, ...] = (
    Country("IN", "India", (
        "india", "bharat", "karnataka", "maharashtra", "telangana", "tamil nadu", "tamilnadu", "kerala",
        "andhra pradesh", "uttar pradesh", "haryana", "gujarat", "rajasthan", "west bengal", "punjab", "odisha",
        "madhya pradesh", "goa", "bihar", "jharkhand", "chhattisgarh", "uttarakhand", "assam", "chandigarh",
        "bengaluru", "bangalore", "mumbai", "bombay", "pune", "hyderabad", "secunderabad", "chennai", "delhi",
        "new delhi", "ncr", "delhi ncr", "gurugram", "gurgaon", "noida", "greater noida", "ghaziabad", "faridabad",
        "kolkata", "ahmedabad", "kochi", "cochin", "jaipur", "indore", "coimbatore", "thiruvananthapuram",
        "trivandrum", "mysuru", "mysore", "nagpur", "bhubaneswar", "vadodara", "lucknow", "visakhapatnam", "thane",
        "navi mumbai", "mohali", "surat", "nashik", "mangaluru", "mangalore", "madurai", "bhopal", "patna", "ranchi",
        "dehradun", "guwahati", "vijayawada", "hubballi", "belagavi", "kanpur", "nagercoil", "trichy",
        "tiruchirappalli", "pondicherry", "puducherry",
    )),
    Country("US", "United States", (
        "united states", "united states of america", "usa", "us", "america", "california", "new york", "nyc",
        "texas", "washington dc", "massachusetts", "illinois", "florida", "colorado", "new jersey", "virginia",
        "north carolina", "pennsylvania", "oregon", "arizona", "utah", "minnesota", "michigan", "ohio",
        "san francisco", "bay area", "seattle", "austin", "boston", "chicago", "los angeles", "san jose",
        "san diego", "denver", "atlanta", "dallas", "houston", "miami", "palo alto", "mountain view",
        "sunnyvale", "menlo park", "redwood city", "santa clara", "portland", "phoenix", "raleigh", "pittsburgh",
    )),
    Country("GB", "United Kingdom", (
        "united kingdom", "uk", "great britain", "britain", "england", "scotland", "wales", "northern ireland",
        "london", "manchester", "edinburgh", "glasgow", "birmingham", "bristol", "cambridge", "oxford", "leeds",
        "belfast", "reading",
    )),
    Country("CA", "Canada", ("canada", "toronto", "vancouver", "montreal", "ottawa", "calgary", "waterloo",
                             "ontario", "british columbia", "quebec", "alberta")),
    Country("DE", "Germany", ("germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt",
                              "cologne", "stuttgart", "düsseldorf")),
    Country("NL", "Netherlands", ("netherlands", "the netherlands", "holland", "amsterdam", "rotterdam",
                                  "utrecht", "eindhoven", "the hague")),
    Country("IE", "Ireland", ("ireland", "dublin", "cork", "galway")),
    Country("FR", "France", ("france", "paris", "lyon", "toulouse")),
    Country("ES", "Spain", ("spain", "madrid", "barcelona")),
    Country("PL", "Poland", ("poland", "warsaw", "krakow", "kraków", "wroclaw", "wrocław")),
    Country("SE", "Sweden", ("sweden", "stockholm", "gothenburg")),
    Country("CH", "Switzerland", ("switzerland", "zurich", "zürich", "geneva", "basel")),
    Country("SG", "Singapore", ("singapore",)),
    Country("AE", "United Arab Emirates", ("united arab emirates", "uae", "dubai", "abu dhabi", "sharjah")),
    Country("SA", "Saudi Arabia", ("saudi arabia", "ksa", "riyadh", "jeddah", "dammam")),
    Country("QA", "Qatar", ("qatar", "doha")),
    Country("AU", "Australia", ("australia", "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra")),
    Country("NZ", "New Zealand", ("new zealand", "auckland", "wellington")),
    Country("JP", "Japan", ("japan", "tokyo", "osaka")),
    Country("MY", "Malaysia", ("malaysia", "kuala lumpur")),
    Country("PH", "Philippines", ("philippines", "manila", "makati", "cebu")),
    Country("VN", "Vietnam", ("vietnam", "viet nam", "ho chi minh city", "hanoi", "saigon")),
    Country("ID", "Indonesia", ("indonesia", "jakarta", "bali")),
    Country("BR", "Brazil", ("brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro")),
    Country("MX", "Mexico", ("mexico", "méxico", "mexico city", "guadalajara")),
    Country("IL", "Israel", ("israel", "tel aviv")),
    Country("ZA", "South Africa", ("south africa", "cape town", "johannesburg")),
)
BY_CODE = {c.code: c for c in COUNTRIES}
# Locations that say "anywhere" rather than naming a place.
WORLDWIDE_TERMS = ("worldwide", "anywhere", "global", "globally", "any location", "work from anywhere")
REMOTE_ONLY = {"remote", "fully remote", "100% remote", "remote first", "remote only", "work from home", "wfh",
                "flexible remote", "flexible", "distributed", "home based", "homebased", "virtual"}

# Characters that separate parts of a location.
SEPARATORS = ",()/|;-–—:·•"


def normalize(text: str | None) -> str:
    """" bengaluru  karnataka  india " — lower case, no dots, separators as spaces, padded for whole words."""
    out = (text or "").lower().replace(".", "")
    for ch in SEPARATORS:
        out = out.replace(ch, " ")
    return f" {' '.join(out.split())} "


def _has(norm: str, term: str) -> bool:
    return f" {term} " in norm


def place_terms(query: str) -> list[str]:
    """Every name that means the place in ``query``: "Bangalore" → bengaluru, bangalore; "Delhi NCR" → the NCR."""
    q = " ".join(normalize(query).split())
    if not q:
        return []
    country = country_for_name(q)
    terms = [] if country is not None and len(q) <= 3 else [q]  # a code such as "in" or "us" is not a word to find
    if q in METROS:
        terms += METROS[q]
    for group in CITY_ALIASES:
        if q in group:
            terms += group
    if country is not None:
        terms += country.terms
    return list(dict.fromkeys(terms))


_COUNTRY_NICKNAMES = {"uk": "GB", "great britain": "GB", "britain": "GB", "england": "GB", "usa": "US", "us": "US",
                      "america": "US", "united states of america": "US", "uae": "AE", "ksa": "SA", "bharat": "IN",
                      "holland": "NL", "the netherlands": "NL", "deutschland": "DE", "viet nam": "VN"}


def country_for_name(name: str) -> Country | None:
    """A country by its code ("IN"), its name ("india") or a common short name ("uk", "usa")."""
    key = " ".join(normalize(name).split())
    if key.upper() in BY_CODE:
        return BY_CODE[key.upper()]
    if key in _COUNTRY_NICKNAMES:
        return BY_CODE[_COUNTRY_NICKNAMES[key]]
    return next((c for c in COUNTRIES if key == c.name.lower()), None)


def countries_of(location: str | None) -> list[str]:
    """ISO codes of every country the location names ("Bengaluru or London" → IN, GB)."""
    norm = normalize(location)
    return [c.code for c in COUNTRIES if any(_has(norm, t) for t in c.terms)]


def is_worldwide(location: str | None, work_mode: str | None = None) -> bool:
    """A remote role open anywhere: the location names no country, or says worldwide/anywhere."""
    norm = normalize(location)
    if any(_has(norm, t) for t in WORLDWIDE_TERMS):
        return True
    if countries_of(location):
        return False
    bare = " ".join(norm.split())
    return (work_mode == "remote" and not bare) or bare in REMOTE_ONLY


def same_place(location: str | None, preferred: str) -> bool:
    """Does a job's location satisfy one preferred place (a city, metro, alias or whole country)?"""
    norm = normalize(location)
    return any(_has(norm, t) for t in place_terms(preferred))


def region_counts(rows: list[tuple[str | None, str | None]]) -> list[dict]:
    """Countries present in (location, work_mode) rows, with counts, most jobs first; plus remote-worldwide."""
    counts: dict[str, int] = {}
    worldwide = 0
    for location, work_mode in rows:
        for code in countries_of(location):
            counts[code] = counts.get(code, 0) + 1
        if work_mode == "remote" and is_worldwide(location, work_mode):
            worldwide += 1
    return region_list(counts, worldwide)


def region_list(counts: dict[str, int], worldwide: int) -> list[dict]:
    """The region filter's options: countries by job count (most first), then remote-anywhere."""
    out = [{"code": code, "name": BY_CODE[code].name, "count": n}
           for code, n in sorted(counts.items(), key=lambda kv: (-kv[1], BY_CODE[kv[0]].name)) if code in BY_CODE]
    return out + ([{"code": "REMOTE", "name": "Remote, anywhere", "count": worldwide}] if worldwide else [])


def is_country_code(code: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{2}", code or "")) and code in BY_CODE


# ---------------------------------------------------------------- stored per job (``job_posting`` geo columns)

REMOTE_NONE, REMOTE_COUNTRY, REMOTE_ANYWHERE = "none", "country", "anywhere"

# Country terms that are not cities: country names, nicknames, states, provinces and areas.
_NOT_CITIES = frozenset({
    *(c.name.lower() for c in COUNTRIES), *_COUNTRY_NICKNAMES,
    "karnataka", "maharashtra", "telangana", "tamil nadu", "tamilnadu", "kerala", "andhra pradesh", "uttar pradesh",
    "haryana", "gujarat", "rajasthan", "west bengal", "punjab", "odisha", "madhya pradesh", "goa", "bihar", "jharkhand",
    "chhattisgarh", "uttarakhand", "assam", "ncr", "delhi ncr", "united states of america", "california", "new york",
    "texas", "massachusetts", "illinois", "florida", "colorado", "new jersey", "virginia", "north carolina",
    "pennsylvania", "oregon", "arizona", "utah", "minnesota", "michigan", "ohio", "bay area", "great britain",
    "scotland", "wales", "northern ireland", "ontario", "british columbia", "quebec", "alberta", "bali",
})
# "new york" is a state and a city: shown as the city when nothing more precise is named.
_CITY_TOO = frozenset({"new york"})
_CANONICAL_CITY = {name: group[0] for group in CITY_ALIASES for name in group}
CITY_TERMS: tuple[str, ...] = tuple(dict.fromkeys(
    [t for c in COUNTRIES for t in c.terms if t not in _NOT_CITIES or t in _CITY_TOO]
    + [n for group in CITY_ALIASES for n in group if n not in _NOT_CITIES or n in _CITY_TOO]))


@dataclass(frozen=True)
class Place:
    """What ``job_posting`` stores about a job's location, derived once at ingest."""

    norm: str  # ``normalize(location)``: the text the location filter searches, whole words
    country: str | None  # ISO code of the first country the location names
    other_countries: str | None  # any further ones, space-padded (" GB US "), else None
    city: str | None  # canonical name of the first known city ("bengaluru" for "Bangalore"), else None
    remote_scope: str  # none | country (remote, limited to a place) | anywhere (remote, open anywhere)


def _first(norm: str, terms: tuple[str, ...] | list[str]) -> tuple[int, int] | None:
    """(position, -length) of the earliest, then longest, whole-word term in ``norm``; None if none."""
    best = None
    for term in terms:
        i = norm.find(f" {term} ")
        if i >= 0 and (best is None or (i, -len(term)) < best[:2]):
            best = (i, -len(term), term)
    return best


def locate(location: str | None, work_mode: str | None) -> Place:
    norm = normalize(location)
    found = []
    for c in COUNTRIES:
        hit = _first(norm, c.terms)
        if hit is not None:
            found.append((hit[:2], c.code))
    codes = [code for _, code in sorted(found)]  # in the order the location names them
    city_hit = _first(norm, CITY_TERMS)
    city = _CANONICAL_CITY.get(city_hit[2], city_hit[2]) if city_hit else None
    scope = REMOTE_NONE
    if work_mode == "remote":
        scope = REMOTE_ANYWHERE if is_worldwide(location, work_mode) else REMOTE_COUNTRY
    return Place(norm=norm, country=codes[0] if codes else None,
                 other_countries=f" {' '.join(codes[1:])} " if len(codes) > 1 else None, city=city, remote_scope=scope)
