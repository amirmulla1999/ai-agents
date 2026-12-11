"""Deterministic job-description parsing: skills (required vs preferred), experience, work mode,
salary, education and restrictions. Results carry ``PARSER_VERSION`` so a stored match can be
reproduced from the stored description.
"""

from __future__ import annotations

import re

from typing import NamedTuple

from ..domain import ParsedJob, RawJob, SalaryPeriod
from ..skills import extract_domain_terms, extract_skills
from ..text import keywords, normalize

PARSER_VERSION = "jd-3"  # jd-3: salary kept as written (amount, currency, period) beside LPA

_REQUIRED_HEADINGS = re.compile(
    r"^(requirements?|qualifications?|minimum qualifications|basic qualifications|required( skills| qualifications)?|"
    r"must[- ]haves?|what you('ll| will)? (need|bring)|what we('re| are) looking for|who you are|you have|"
    r"skills( required| and experience)?|key skills|technical skills|eligibility|desired profile|candidate profile)\b",
    re.IGNORECASE,
)
_PREFERRED_HEADINGS = re.compile(
    r"^(preferred( qualifications| skills)?|nice[- ]to[- ]haves?|good[- ]to[- ]haves?|bonus( points)?|"
    r"pluses|it('s| is|'d be)? a plus|additional qualifications|desirable)\b",
    re.IGNORECASE,
)
_RESPONSIBILITY_HEADINGS = re.compile(
    r"^(responsibilities|key responsibilities|what you('ll| will) do|the role|role and responsibilities|"
    r"your responsibilities|job description|about the role|in this role)\b",
    re.IGNORECASE,
)
_OTHER_HEADINGS = re.compile(
    r"^(about (us|the company|the team)|benefits|perks|what we offer|why join|compensation|equal opportunity|"
    r"our values|how to apply|location)\b",
    re.IGNORECASE,
)
_PREFERRED_LINE = re.compile(r"\b(nice to have|good to have|preferred|is a plus|a plus|bonus|desirable|ideally)\b", re.I)

_EXPERIENCE = re.compile(
    r"(?P<min>\d{1,2}(?:\.\d)?)\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(?P<max>\d{1,2}(?:\.\d)?)\s*\+?)?\s*"
    r"(?:years?|yrs?)(?:\s+of)?(?:\s+\w+){0,4}?\s+(?:experience|exp\b)",
    re.IGNORECASE,
)
_EXPERIENCE_ALT = re.compile(
    r"(?:experience|exp)\s*(?:of|:)?\s*(?P<min>\d{1,2})\s*(?:\+|(?:-|–|to)\s*(?P<max>\d{1,2}))?\s*(?:years?|yrs?)",
    re.IGNORECASE,
)

_LPA_RANGE = re.compile(
    r"(?:₹|inr|rs\.?)?\s*(?P<a>\d{1,3}(?:\.\d+)?)\s*(?:-|–|to)\s*(?P<b>\d{1,3}(?:\.\d+)?)\s*(?:lpa|lakhs?(?: per annum)?|l\b)",
    re.IGNORECASE,
)
_LPA_SINGLE = re.compile(r"(?:up to|upto|max(?:imum)?)?\s*(?:₹|inr|rs\.?)?\s*(?P<a>\d{1,3}(?:\.\d+)?)\s*(?:lpa|lakhs per annum)", re.I)
_INR_RANGE = re.compile(
    r"(?:₹|inr|rs\.?)\s*(?P<a>\d{1,3}(?:,\d{2,3})+|\d{6,8})\s*(?:-|–|to)\s*(?:₹|inr|rs\.?)?\s*(?P<b>\d{1,3}(?:,\d{2,3})+|\d{6,8})",
    re.IGNORECASE,
)
# Pay in a currency other than LPA: "$120k–150k a year", "£450 - £550 per day", "EUR 4,000/month", "Up to £30 an hour".
_CURRENCY_SIGNS = {"$": "USD", "us$": "USD", "c$": "CAD", "a$": "AUD", "s$": "SGD", "€": "EUR", "£": "GBP", "₹": "INR",
                   "rs": "INR", "rs.": "INR"}
_CURRENCY_CODES = ("USD", "EUR", "GBP", "INR", "CAD", "AUD", "SGD", "CHF", "AED", "NZD", "JPY", "SEK", "NOK", "DKK", "PLN")
_CUR = r"(?:us\$|c\$|a\$|s\$|\$|€|£|₹|rs\.?(?=\s*\d)|\b(?:" + "|".join(_CURRENCY_CODES) + r")\b)"
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[km]\b)?"
_MONEY = re.compile(
    rf"(?P<cur>{_CUR})\s*(?P<a>{_AMOUNT})(?:\s*(?:-|–|—|to)\s*(?:{_CUR})?\s*(?P<b>{_AMOUNT}))?",
    re.IGNORECASE,
)
_PERIOD_AFTER = (
    ("hour", re.compile(r"^\W{0,3}(?:per|an|a|/|each)?\s*(?:hour|hr)\b|^\s*(?:hourly|p/?h)\b", re.I)),
    ("day", re.compile(r"^\W{0,3}(?:per|a|/|each)?\s*day\b|^\s*(?:daily|p/?d|per diem)\b", re.I)),
    ("month", re.compile(r"^\W{0,3}(?:per|a|/|each)?\s*(?:month|mo|mth)\b|^\s*(?:monthly|p\.?m\.?(?!\w))", re.I)),
    ("year", re.compile(r"^\W{0,3}(?:per|a|/|each)?\s*(?:year|yr|annum)\b|^\s*(?:annually|yearly|p\.?a\.?(?!\w)|ote\b)",
                        re.I)),
)
_PERIOD_BEFORE = (
    ("hour", re.compile(r"\bhourly\b|\bper hour\b", re.I)),
    ("day", re.compile(r"\b(?:day|daily) rate\b|\bper day\b", re.I)),
    ("month", re.compile(r"\bmonthly\b|\bper month\b", re.I)),
    ("year", re.compile(r"\bannual\b|\byearly\b|\bper (?:year|annum)\b|\bbase salary\b", re.I)),
)
_UP_TO = re.compile(r"\b(?:up ?to|max(?:imum)?|not more than)\s*$", re.I)
_FROM = re.compile(r"\b(?:from|starting (?:at|from)|min(?:imum)?|at least)\s*$", re.I)
_PAY_WORDS = re.compile(r"\b(salary|pay|paying|compensation|base|ctc|package|remuneration|rate|wage|earn|ote|range|"
                        r"stipend|per annum|gross|band)\b", re.I)
_NOT_PAY = re.compile(r"^\W{0,3}(?!(?:plus|and|with)\b)(?:[a-z-]+\s+)?(allowance|stipend for|bonus|budget|funding|raised|revenue|series [a-e]|"
                      r"voucher|credit|reimburse\w*|equity)\b", re.I)
_MIN_AMOUNT = {"hour": 5, "day": 40, "month": 300, "year": 3000}
# Hours, days and months in a working year: what "per hour" etc. is multiplied by to compare with LPA.
ANNUAL_FACTOR: dict[str, float] = {"year": 1, "month": 12, "day": 250, "hour": 2000}

_DEGREE = re.compile(
    r"(?:(?i:\b(?:b\.?\s?tech|bachelor'?s?|master'?s?|m\.?\s?tech|ph\.?d|mca|bca|b\.?sc|m\.?sc)\b|\bdegree\b(?= in|\s*\())"
    # Short forms only in their exact capitalisation: "be"/"ms" are ordinary words ("will be", "MS Windows").
    r"|\bB\.E\.?|\bBE\b(?=\s*(?:/|in\b|\())|\bM\.S\.(?=\s)|\bMS\b(?=\s+in\b))"
    r"[^.\n]{0,80}"
)
_MANDATORY = re.compile(r"\b(mandatory|must|required|only)\b", re.I)
# Only a mandatory *technical* degree can exclude a non-technical bachelor's.
TECHNICAL_DEGREE = re.compile(r"computer|engineering|information technology|\bIT\b|b\.?\s?tech|\bB\.?E\b|m\.?\s?tech|\bmca\b|technical",
                              re.IGNORECASE)
_EQUIVALENT = re.compile(r"\b(or equivalent|equivalent (practical )?experience|or related experience)\b", re.I)
_CERT = re.compile(r"[^.\n]{0,40}\b(certified|certification|certificate)\b[^.\n]{0,60}", re.I)
_RESTRICTIONS = (
    (re.compile(r"\b(us|u\.s\.) citizens? only\b|\bmust be a (us|u\.s\.) citizen\b", re.I), "US citizenship required"),
    (re.compile(r"\bsecurity clearance\b", re.I), "security clearance required"),
    (re.compile(r"\bno (visa )?sponsorship\b|\bunable to sponsor\b|\bwill not sponsor\b", re.I), "no visa sponsorship"),
    (re.compile(r"\bwomen candidates only\b|\bfemale candidates only\b", re.I), "restricted to a specific group"),
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

SENIORITY_ORDER = ("intern", "junior", "mid", "senior", "lead", "staff", "manager")


def seniority_from_title(title: str) -> str:
    t = title.lower()
    if re.search(r"\bintern(ship)?\b|\btrainee\b", t):
        return "intern"
    if re.search(r"\b(director|head of|vp|vice president|engineering manager)\b", t):
        return "manager"
    # "Member of Technical Staff" is usually a mid-level title, not Staff Engineer.
    if (re.search(r"\bstaff\b", t) and "technical staff" not in t) or re.search(r"\b(principal|distinguished|architect)\b", t):
        return "staff"
    if re.search(r"\b(lead|tech lead)\b", t):
        return "lead"
    if re.search(r"\b(senior|sr\.?|iii|sde ?3|sde-3|l5)\b", t):
        return "senior"
    if re.search(r"\b(junior|jr\.?|associate|graduate|entry|fresher|sde ?1|sde-1|i)\b", t):
        return "junior"
    return "mid"


def work_mode_from_text(text: str) -> str | None:
    t = text.lower()
    if re.search(r"\bhybrid\b", t):
        return "hybrid"
    if re.search(r"\b(fully remote|100% remote|remote[- ]first|work from home|wfh|remote)\b", t) and not re.search(
        r"\bnot remote\b|\bno remote\b", t
    ):
        return "remote"
    if re.search(r"\b(on[- ]?site|in[- ]office|work from office|wfo)\b", t):
        return "onsite"
    return None


def _sections(text: str) -> list[tuple[str, str]]:
    """Split into (kind, line) where kind is required | preferred | responsibility | other | general."""
    kind = "general"
    out: list[tuple[str, str]] = []
    for line in text.split("\n"):
        stripped = line.strip().lstrip("•*-– ").strip()
        if not stripped:
            continue
        head = stripped.rstrip(":").strip()
        if len(head) <= 60 and not head.endswith("."):
            if _PREFERRED_HEADINGS.match(head):
                kind = "preferred"
                continue
            if _REQUIRED_HEADINGS.match(head):
                kind = "required"
                continue
            if _RESPONSIBILITY_HEADINGS.match(head):
                kind = "responsibility"
                continue
            if _OTHER_HEADINGS.match(head):
                kind = "other"
                continue
        out.append((kind, stripped))
    return out


def _lpa(value: str) -> float:
    return float(value.replace(",", "")) / 100000


class Salary(NamedTuple):
    """Published pay: as written (amounts, ISO 4217 currency, period) and as lakhs per annum for comparison.
    The LPA values are None when the currency has no exchange rate; the written values never depend on one."""

    min_lpa: float | None = None
    max_lpa: float | None = None
    text: str | None = None
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: SalaryPeriod | None = None


def _amount(value: str) -> float:
    v = value.lower().replace(",", "").replace(" ", "")
    if v.endswith("k"):
        return float(v[:-1]) * 1000
    if v.endswith("m"):
        return float(v[:-1]) * 1_000_000
    return float(v)


def _short(value: float) -> str:
    if value >= 1_000_000 and value % 10_000 == 0:
        return f"{value / 1_000_000:g}M"
    if value >= 10_000 and value % 100 == 0:
        return f"{value / 1000:g}k"
    return f"{value:,.2f}".removesuffix(".00")


_SIGNS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}
_PER = {"year": "a year", "month": "a month", "day": "a day", "hour": "an hour"}


def salary_label(lo: float | None, hi: float | None, currency: str, period: str | None) -> str:
    """Pay as people write it: "$120k–150k a year", "₹30–40 LPA", "£450–550 a day", "up to €5k a month"."""
    sign = _SIGNS.get(currency, f"{currency} ")
    lpa = currency == "INR" and period in (None, "year")
    fmt = (lambda v: f"{v / 100000:g}") if lpa else _short
    if lo is not None and hi is not None and lo != hi:
        amount = f"{sign}{fmt(lo)}–{fmt(hi)}"
    elif lo is None and hi is not None:
        amount = f"up to {sign}{fmt(hi)}"
    elif lo is not None and hi is None:
        amount = f"from {sign}{fmt(lo)}"
    else:
        amount = f"{sign}{fmt(lo if lo is not None else hi or 0)}"
    if lpa:
        return f"{amount} LPA"
    return f"{amount} {_PER[period]}" if period else amount


def job_salary_label(job: object) -> str | None:
    """A stored job's pay as written; the stored text for jobs saved before the currency was kept."""
    cur, lo, hi = getattr(job, "salary_currency", None), getattr(job, "salary_min", None), getattr(job, "salary_max", None)
    if cur and (lo is not None or hi is not None):
        return salary_label(lo, hi, cur, getattr(job, "salary_period", None))
    return getattr(job, "salary_text", None)


def salary_from_amounts(lo: float | None, hi: float | None, currency: str, period: str | None,
                        fx: dict[str, float], text: str | None = None) -> Salary:
    """A salary from amounts in their own currency and period, with LPA where a rate is known."""
    cur = currency.upper()
    per = period if period in ANNUAL_FACTOR else "year"
    rate = 1.0 if cur == "INR" else fx.get(cur)

    def lpa(v: float | None) -> float | None:
        return None if v is None or rate is None else round(v * ANNUAL_FACTOR[per] * rate / 100000, 1)

    return Salary(lpa(lo), lpa(hi), text or salary_label(lo, hi, cur, per), lo, hi, cur, per)  # type: ignore[arg-type]


def _money(text: str, fx: dict[str, float]) -> Salary | None:
    """The first plausible pay figure, preferring one introduced by a pay word ("Salary: $120k") over a bare one."""
    fallback: Salary | None = None
    for m in _MONEY.finditer(text):
        sign = m.group("cur").lower()
        cur = _CURRENCY_SIGNS.get(sign) or sign.upper()
        lo, hi = _amount(m.group("a")), _amount(m.group("b")) if m.group("b") else None
        if hi is not None and hi < lo:
            continue  # "$5-$3" is not a range
        after = text[m.end():m.end() + 25]
        before = re.split(r"[.;!?\n]\s", text[max(0, m.start() - 60):m.start()])[-1]  # the same clause only
        paid = bool(_PAY_WORDS.search(before) or (hi is None and (_UP_TO.search(before) or _FROM.search(before))))
        period, end = None, m.end()
        for name, rx in _PERIOD_AFTER:
            if found := rx.search(after):
                period, end = name, m.end() + found.end()
                break
        else:
            period = next((name for name, rx in _PERIOD_BEFORE if rx.search(before)), None)
        if period is None:
            # No period: only a yearly-sized range, or a figure right after a pay word, is a salary ("$5M Series A" is not).
            if (hi or lo) < 10000 or not (hi is not None or paid):
                continue
            period = "year"
        if (hi or lo) < _MIN_AMOUNT[period]:
            continue  # "£5 a day" is an allowance, not a day rate
        start = m.start()
        if hi is None and (up := _UP_TO.search(before)):
            lo, hi, start = None, lo, start - len(up.group(0))
        elif hi is None and (low := _FROM.search(before)):
            start -= len(low.group(0))
        elif hi is None:
            hi = lo
        if _NOT_PAY.search(text[end:end + 40]):
            continue  # "$20k bonus", "£500 a month car allowance"
        found = salary_from_amounts(lo, hi, cur, period, fx, text[start:end].strip())
        if paid:
            return found
        fallback = fallback or found
    return fallback


def parse_salary(text: str, raw: RawJob | None, fx: dict[str, float]) -> Salary:
    if raw and raw.salary_min is not None and raw.salary_currency:
        return salary_from_amounts(raw.salary_min, raw.salary_max or raw.salary_min, raw.salary_currency,
                                   raw.salary_period or "year", fx)
    if m := _LPA_RANGE.search(text):
        lo, hi = float(m.group("a")), float(m.group("b"))
        return Salary(lo, hi, m.group(0).strip(), lo * 100000, hi * 100000, "INR", "year")
    if m := _INR_RANGE.search(text):
        lo, hi = float(m.group("a").replace(",", "")), float(m.group("b").replace(",", ""))
        return Salary(round(_lpa(m.group("a")), 1), round(_lpa(m.group("b")), 1), m.group(0).strip(), lo, hi, "INR", "year")
    if m := _LPA_SINGLE.search(text):
        value = float(m.group("a"))
        upper = "up to" in m.group(0).lower() or "upto" in m.group(0).lower() or "max" in m.group(0).lower()
        return Salary(None if upper else value, value, m.group(0).strip(), None if upper else value * 100000, value * 100000,
                      "INR", "year")
    return _money(text, fx) or Salary()


def parse_job(raw: RawJob, text: str, fx_rates: dict[str, float] | None = None) -> ParsedJob:
    sections = _sections(text)
    has_required_section = any(k == "required" for k, _ in sections)
    required: list[str] = []
    preferred: list[str] = []
    responsibilities: list[str] = []
    for kind, line in sections:
        if kind == "other":
            continue
        found = extract_skills(line)
        if kind == "responsibility":
            responsibilities.append(line)
        if kind == "preferred" or _PREFERRED_LINE.search(line):
            preferred.extend(found)
        elif kind == "required" or not has_required_section:
            required.extend(found)
        else:
            # Mentioned in the responsibilities or intro of a JD that has an explicit requirements list.
            preferred.extend(found)
    required = list(dict.fromkeys(required))
    preferred = [s for s in dict.fromkeys(preferred) if s not in required]
    # Title skills ("Java Developer", "React Engineer") are always required.
    for skill in extract_skills(raw.title):
        if skill not in required:
            required.insert(0, skill)
            if skill in preferred:
                preferred.remove(skill)

    # The employer's own product is not a requirement ("MongoDB" in every MongoDB posting).
    company = set(normalize(raw.company).split())
    if company:
        own = {s for s in required + preferred
               if (words := set(normalize(s).split())) and (words <= company or company <= words)}
        required = [s for s in required if s not in own]
        preferred = [s for s in preferred if s not in own]

    exp_min = exp_max = None
    relevant = "\n".join(line for kind, line in sections if kind != "other")
    for pattern in (_EXPERIENCE, _EXPERIENCE_ALT):
        if m := pattern.search(relevant):
            exp_min = float(m.group("min"))
            exp_max = float(m.group("max")) if m.group("max") else None
            if exp_max is not None and exp_max < exp_min:
                exp_min, exp_max = exp_max, exp_min
            break

    education: list[str] = []
    mandatory = False
    for m in _DEGREE.finditer(relevant):
        # Judge the whole line the degree appears on ("BE/B.Tech required"), not the matched fragment.
        start = relevant.rfind("\n", 0, m.start()) + 1
        end = relevant.find("\n", m.end())
        line = relevant[start:end if end != -1 else None].strip()
        education.append(line[:200])
        if _MANDATORY.search(line) and not _EQUIVALENT.search(line) and TECHNICAL_DEGREE.search(line):
            mandatory = True
    certifications = [m.group(0).strip() for m in _CERT.finditer(relevant)][:5]

    salary = parse_salary(text, raw, fx_rates or {})
    restrictions = [label for pattern, label in _RESTRICTIONS if pattern.search(text)]
    return ParsedJob(
        parser_version=PARSER_VERSION,
        required_skills=required,
        preferred_skills=preferred,
        responsibilities=responsibilities[:30],
        experience_min=exp_min,
        experience_max=exp_max,
        seniority=seniority_from_title(raw.title),
        work_mode=raw.work_mode or work_mode_from_text(f"{raw.location or ''}\n{raw.title}\n{text[:3000]}"),
        employment_type=raw.employment_type,
        salary_min_lpa=salary.min_lpa,
        salary_max_lpa=salary.max_lpa,
        salary_text=salary.text,
        salary_min=salary.min,
        salary_max=salary.max,
        salary_currency=salary.currency,
        salary_period=salary.period,
        education=list(dict.fromkeys(education))[:5],
        education_mandatory=mandatory,
        certifications=certifications,
        domain_terms=extract_domain_terms(text),
        emails=list(dict.fromkeys(e.lower() for e in _EMAIL.findall(text)))[:5],
        restrictions=restrictions,
        keywords=sorted(keywords(" ".join(responsibilities)))[:80],
    )
