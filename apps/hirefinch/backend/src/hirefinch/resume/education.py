"""Read the Education section of a resume into ``EducationEntry`` fields.

Recruiters filter on the degree, the year and the score (CGPA out of 10 or 4, or a percentage), and for
Indian school results on the board (CBSE, ICSE, a state board) and level (10th or 12th). The section is
first split into entries (a line naming a second degree, a second institution or a second set of dates
starts a new one), then each entry's text is taken apart: score and dates first, then the board, then
the remaining comma-, pipe- or dash-separated parts are a degree, a field of study, an institution or a
location. Nothing is dropped: a part that fits no field is kept in ``details``, and ``raw`` keeps the
lines as written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..domain import EducationEntry
from .parser import _MONTH, DATE_RANGE_RE, Line, parse_point

# ---------------------------------------------------------------- what a part is

# (pattern, level). Checked together; the match that starts first wins ("Senior Secondary School" is 12th).
_DEGREES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bph\.?\s?d\b\.?|\bdoctor(?:ate| of philosophy)\b|\bd\.\s?phil\b", re.I), "doctorate"),
    (re.compile(r"\bpgd(?:m|bm|ba)\b|\bpost[\s-]?graduate\s+diploma\s+in\s+(?:business\s+)?management\b", re.I), "masters"),
    (re.compile(r"\bp\.?\s?g\.?\s+diploma\b|\bpost[\s-]?graduate\s+diploma\b|\bdiploma\b", re.I), "diploma"),
    (re.compile(r"\bm\.?\s?tech\b\.?|\bm\.\s?e\.|\bm\.?\s?sc\b\.?|\bm\.\s?s\.|\bmba\b|\bmca\b|\bm\.?\s?com\b\.?|"
                r"\bm\.\s?a\.|\bll\.?\s?m\b\.?|\bm\.?\s?phil\b|\bm\.?\s?pharm\b|\bm\.?\s?arch\b|\bm\.\s?des\b|"
                r"\bmaster'?s?\b|\bpost[\s-]?graduat(?:e|ion)\b", re.I), "masters"),
    (re.compile(r"\bMS\b(?!\s+(?:Office|Excel|Word|SQL|Dynamics|Project|Teams|Access))"), "masters"),
    (re.compile(r"\bb\.?\s?tech\b\.?|\bb\.\s?e\b\.?|\bb\.?\s?sc\b\.?|\bb\.\s?s\.|\bbca\b|\bbba\b|\bbbm\b|\bbms\b|"
                r"\bb\.?\s?com\b\.?|\bb\.\s?a\.|\bll\.?\s?b\b\.?|\bmbbs\b|\bb\.?\s?pharm\b\.?|\bb\.?\s?arch\b\.?|"
                r"\bb\.\s?des\b|\bb\.\s?ed\b|\bbachelor'?s?\b|\bunder[\s-]?graduat(?:e|ion)\b", re.I), "bachelors"),
    (re.compile(r"\b(?:BE|BA|BS)\b"), "bachelors"),
    (re.compile(r"\b(?:12th|xiith|xii|class\s*12|std\.?\s*12|grade\s*12|h\.?s\.?c\b\.?|higher\s+secondary|"
                r"senior\s+secondary|intermediate|aissce|pre[\s-]?university|(?:ii\s*)?puc)\b", re.I), "class_12"),
    (re.compile(r"\b(?:10th|xth|class\s*x|class\s*10|std\.?\s*(?:x|10)|grade\s*10|s\.?s\.?c\b\.?|s\.?s\.?l\.?c\b\.?|"
                r"matric(?:ulation)?|secondary\s+school(?:\s+certificate)?|aisse)\b", re.I), "class_10"),
]

_INSTITUTION = re.compile(
    r"\b(?:universit(?:y|ies)|univ\b\.?|college|institute|institution|school|academy|vidyalaya|vidyapeeth|vidyapith|"
    r"mahavidyalaya|polytechnic|campus|iit|nit|iiit|iim|bits|vit|srm|amity|manipal|symbiosis|nmims|xlri|"
    r"convent|gurukul|faculty of)\b", re.I)

# Words that mark a part as a field of study rather than a place ("B.Tech, Computer Science").
_SUBJECT = re.compile(
    r"\b(?:computer|science|engineering|technology|information|commerce|arts|electronics?|electrical|mechanical|"
    r"civil|chemical|instrumentation|telecommunication|management|finance|marketing|accounting|accountancy|"
    r"economics|physics|chemistry|mathematics|maths?|statistics|biology|biotechnology|business|communication|"
    r"humanities|pcm|pcb|pcmb|hr|human resources?|operations|analytics|data|design|law|pharmacy|medicine|"
    r"psychology|sociology|history|english|literature|applications|systems|software|ai|it|cse|ece|eee)\b", re.I)

_BOARDS = [
    (re.compile(r"\bCBSE\b"), "CBSE"),
    (re.compile(r"\bICSE\b"), "ICSE"),
    (re.compile(r"\bISC\b"), "ISC"),
    (re.compile(r"\bIGCSE\b"), "IGCSE"),
    (re.compile(r"\bNIOS\b"), "NIOS"),
    (re.compile(r"\bIB\b|\binternational baccalaureate\b", re.I), "IB"),
]
# "Maharashtra State Board", "State Board", "Karnataka Board of Secondary Education", "UP Board".
_STATE_BOARD = re.compile(
    r"(?P<name>(?:[A-Z][\w.]*\s+){0,4}?)(?P<kind>(?i:state\s+board(?:\s+of\s+[a-z&\s]+?education)?|"
    r"board\s+of\s+[a-z&\s]+?education)|Board\b)")
_LEVEL_OF_BOARD = {"ICSE": "class_10", "ISC": "class_12"}

# ---------------------------------------------------------------- score and dates

_NUM = r"\d{1,3}(?:\.\d{1,2})?"
_CGPA_WORD = r"(?:c\.?\s?g\.?\s?p\.?\s?a\.?|s\.?g\.?p\.?a\.?|g\.?p\.?a\.?|cpi|cgpi|pointer)"
_SCORES = [
    re.compile(rf"(?i)\b(?P<kind>{_CGPA_WORD})(?:\s+of)?\s*[:=\-–]?\s*(?P<v>{_NUM})(?:\s*(?:/|out\s+of)\s*(?P<of>\d{{1,3}}(?:\.0+)?))?"),
    re.compile(rf"(?i)(?P<v>{_NUM})(?:\s*(?:/|out\s+of)\s*(?P<of>\d{{1,3}}(?:\.0+)?))?\s*(?P<kind>{_CGPA_WORD})(?![a-z])"),
    re.compile(rf"(?i)(?:\b(?:percentage|marks|aggregate|score|result)\s*(?:of\s*)?[:\-–]?\s*)?(?P<v>{_NUM})\s*(?P<kind>%|percent(?:age)?\b)"),
    re.compile(rf"(?i)\b(?P<kind>percentage|aggregate)\s*[:\-–]?\s*(?P<v>{_NUM})\b(?!\s*/)"),
    re.compile(r"(?<![\d.])(?P<v>\d{1,2}\.\d{1,2})\s*/\s*(?P<of>10|4)(?:\.0+)?\b"),
]
_YEAR = r"(?:19[5-9]\d|20[0-4]\d)"
_POINT_RE = re.compile(rf"(?i)\b(?:{_MONTH}\.?\s+{_YEAR}|\d{{1,2}}/{_YEAR}|{_YEAR})\b")
_ONGOING = re.compile(r"(?i)\b(?:pursuing|ongoing|expected|exp\.|currently\s+studying|in\s+progress)\b")
# A label left behind once the year is taken out ("Year of passing:", "Batch").
_DATE_LABEL = re.compile(r"(?i)^(?:year\s+of\s+(?:passing|completion|graduation)|passing\s+year|passed\s+out(?:\s+in)?|"
                         r"graduat(?:ed|ion)(?:\s+in)?|batch(?:\s+of)?|class\s+of|completed(?:\s+in)?|"
                         r"pursuing|ongoing|expected|exp\.|currently\s+studying|in\s+progress)\s*[:\-–]?$")
_SCORE_LABEL = re.compile(r"(?i)^(?:with\s+)?(?:score|marks|result|grade|percentage|aggregate|cgpa|gpa)\s*[:\-–]?$")
# Separate lines that belong to the entry above ("Relevant coursework: …", "Thesis: …").
_DETAIL_LABEL = re.compile(r"(?i)^(?:relevant\s+)?(?:course\s*work|courses|subjects|thesis|dissertation|project|"
                           r"honou?rs|awards?|achievements?|activities|specialisation|specialization|minor)\b.*:")

_SPLIT = re.compile(r"\s*\|\s*|\s*;\s*|\s+[–—-]\s+|\s*[–—]\s*(?=[A-Z(])|\s+(?:from|at)\s+(?=[A-Z])")


def _parts(text: str) -> list[str]:
    """Split on separators that are outside parentheses: "B.Tech (CSE, AI), IIT Delhi" is two parts."""
    out, depth, current = [], 0, ""
    i = 0
    while i < len(text):
        ch = text[i]
        depth += ch == "("
        depth -= ch == ")"
        if depth <= 0:
            if ch == ",":
                out.append(current)
                current, i = "", i + 1
                continue
            if m := _SPLIT.match(text, i):
                if m.end() > i:
                    out.append(current)
                    current, i = "", m.end()
                    continue
        current += ch
        i += 1
    out.append(current)
    return [p for p in (_clean(x) for x in out) if p]


def _clean(text: str) -> str:
    text = re.sub(r"^[\s|·,:;–—-]+|[\s|·,:;–—-]+$", "", " ".join(text.split()))
    while text.startswith("(") and text.endswith(")") and text.count("(") == 1:
        text = text[1:-1].strip()
    if text.count("(") != text.count(")"):
        text = text.strip("()").strip()
    return text


def _degree(text: str) -> tuple[re.Match[str], str] | None:
    found = [(m, level) for pattern, level in _DEGREES if (m := pattern.search(text))]
    return min(found, key=lambda f: (f[0].start(), -(f[0].end() - f[0].start()))) if found else None


def _take_score(text: str) -> tuple[str, float | None, str | None, str]:
    """(text without the score, score, scale, the score as written). A score on another scale (out of 5,
    marks out of 500) is left in the text."""
    for pattern in _SCORES:
        for m in pattern.finditer(text):
            value = float(m.group("v"))
            kind = (m.groupdict().get("kind") or "").lower()
            of = m.groupdict().get("of")
            if "%" in kind or kind.startswith(("percent", "aggregate")):
                scale = "percent"
            elif of is not None:
                scale = {10: "cgpa_10", 4: "cgpa_4"}.get(int(float(of)))
            else:
                scale = "cgpa_4" if value <= 4 else "cgpa_10"
            limit = {"percent": 100, "cgpa_10": 10, "cgpa_4": 4}.get(scale or "", 0)
            if scale is None or not 0 < value <= limit:
                continue
            return text[: m.start()] + " | " + text[m.end():], value, scale, m.group(0)
    return text, None, None, ""


@dataclass
class _Block:
    main: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)
    has_degree: bool = False
    has_institution: bool = False
    has_date: bool = False

    def empty(self) -> bool:
        return not self.main and not self.details


def _signals(text: str) -> tuple[bool, bool, bool, bool]:
    """(names a degree or school level, names an institution, has dates, has a score or board)."""
    scoreless, score, _, _ = _take_score(text)
    board = _board(text)[1] is not None
    return (_degree(scoreless) is not None, bool(_INSTITUTION.search(text)),
            bool(DATE_RANGE_RE.search(scoreless) or _POINT_RE.search(scoreless)), score is not None or board)


def _blocks(lines: list[Line]) -> list[_Block]:
    blocks: list[_Block] = [_Block()]
    for line in lines:
        text = line.text.strip()
        if not text:
            continue
        current = blocks[-1]
        degree, institution, dated, scored = _signals(text)
        if _DETAIL_LABEL.match(text) and not current.empty():
            current.details.append(text)
            continue
        if not (degree or institution or dated or scored):
            # A bullet or a plain line saying something else ("First class with distinction") belongs to the
            # entry above; before any entry it starts one.
            if current.empty() or (not line.bullet and not (current.has_degree and current.has_institution)):
                current.main.append(text)
            else:
                current.details.append(text)
            continue
        starts_new = (degree and current.has_degree) or (
            institution and not degree and current.has_institution and (current.has_degree or current.has_date)) or (
            dated and current.has_date and (degree or institution))
        if starts_new and not current.empty():
            current = _Block()
            blocks.append(current)
        current.main.append(text)
        current.has_degree |= degree
        current.has_institution |= institution
        current.has_date |= dated
    return [b for b in blocks if not b.empty()]


def _board(text: str) -> tuple[str, str | None]:
    for pattern, name in _BOARDS:
        if m := pattern.search(text):
            return text[: m.start()] + " | " + text[m.end():], name
    for m in _STATE_BOARD.finditer(text):
        words = m.group("name").split()
        # "HSC Board" or "SSC Board": the level word is the degree, not part of the board's name.
        while words and _degree(words[0]):
            words.pop(0)
        if m.group("kind").lower() == "board" and not words:
            continue
        name = " ".join([*words, " ".join(m.group("kind").split())])
        start = m.start("name") + m.group("name").index(words[0]) if words else m.start("kind")
        return text[:start] + " | " + text[m.end():], name
    return text, None


def _split_degree(part: str, match: re.Match[str]) -> tuple[str, str | None]:
    """("B.Tech", "Computer Science") from "B.Tech in Computer Science"; long forms ("Bachelor of
    Technology") run to " in ", a bracket or the end."""
    end = match.end()
    rest = part[end:]
    if re.match(r"(?i)(?:'s)?\s+(?:degree\b|of\s)", rest):
        stop = re.search(r"\s+in\s+|\s*\(|\s+[-–—]\s+|$", rest[1:])
        end += 1 + (stop.start() if stop else len(rest) - 1)
        rest = part[end:]
    # A bracket right after the degree that is itself a degree or "Hons" belongs to it: "Bachelor of
    # Technology (B.Tech)", "Class XII (HSC)", "B.Sc (Hons)".
    while m := re.match(r"\s*\(([^()]*)\)", rest):
        inner = m.group(1)
        if _degree(inner) or re.fullmatch(r"(?i)\s*hons\.?|honou?rs\s*", inner):
            end += m.end()
            rest = part[end:]
        else:
            break
    if m := re.match(r"(?i)\s*(?:\(?hons\.?\)?|honou?rs)(?=\s|$)", rest):
        end += m.end()
        rest = part[end:]
    degree = _clean(part[:end])
    degree = re.sub(r"(?i)^(?:pursuing|completed|currently\s+pursuing)\s+", "", degree)
    field_of_study = _clean(re.sub(r"(?i)^\s*(?:in|of|with|specialis(?:ing|ation)\s+in|specializ(?:ing|ation)\s+in|major\s+in)\s+", "", rest))
    return degree, field_of_study if re.search(r"\w", field_of_study) else None


def parse_entry(main: list[str], details: list[str] | None = None) -> EducationEntry:
    """One qualification from its lines (``main``) and any lines that only add to it (``details``)."""
    raw = " | ".join(main)
    text = raw.replace("\u2019", "'")
    entry: dict = {"raw": raw, "details": list(details or [])}
    is_current = bool(_ONGOING.search(text))

    text, score, scale, _ = _take_score(text)
    if score is not None:
        entry["score"], entry["scale"] = score, scale

    if m := DATE_RANGE_RE.search(text):
        entry["start"], end = parse_point(m.group("start")), parse_point(m.group("end"))
        entry["end"], entry["date_text"] = end, " ".join(m.group(0).split())
        is_current = is_current or end is None
        text = text[: m.start()] + " | " + text[m.end():]
    elif m := _POINT_RE.search(text):
        entry["end"], entry["date_text"] = parse_point(m.group(0)), " ".join(m.group(0).split())
        before = re.search(r"(?i)\b(?:expected|exp\.)\s*[:\-]?\s*$", text[: m.start()])
        if before:
            entry["date_text"] = f"Expected {entry['date_text']}"
            text = text[: before.start()] + " | " + text[m.end():]
        else:
            text = text[: m.start()] + " | " + text[m.end():]
    entry["is_current"] = is_current

    text, board = _board(text)
    entry["board"] = board
    text = re.sub(r"\(\s*[|,;\s]*\)", " | ", text)  # brackets emptied by taking the board or score out

    parts = [p for p in _parts(text) if not _DATE_LABEL.match(p) and not _SCORE_LABEL.match(p)]
    kinds: list[str] = []
    level = None
    for part in parts:
        found = _degree(part)
        if found and "degree" not in entry:
            match, level = found
            entry["degree"], field_of_study = _split_degree(part, match)
            if field_of_study:
                entry["field"] = field_of_study
            kinds.append("degree")
        elif _INSTITUTION.search(part) and not found:
            kinds.append("institution")
        else:
            kinds.append("other")

    others = [i for i, k in enumerate(kinds) if k == "other"]
    has_institution = "institution" in kinds
    leftovers: list[str] = []
    for i in others:
        part = parts[i]
        after_degree = i > 0 and kinds[i - 1] == "degree"
        if (after_degree and "field" not in entry and not re.search(r"\d", part)
                and (_SUBJECT.search(part) or has_institution or len(others) > 1)):
            entry["field"] = part
            kinds[i] = "field"
        elif not has_institution and "degree" in entry and not re.search(r"\d", part):
            kinds[i] = "institution"
            has_institution = True
        elif ("institution" in kinds[:i] and len(part.split()) <= 3 and not re.search(r"\d", part)
              and not _SUBJECT.search(part)):
            kinds[i] = "location"
        else:
            leftovers.append(part)
    institutions = [parts[i] for i, k in enumerate(kinds) if k == "institution"]
    locations = [parts[i] for i, k in enumerate(kinds) if k == "location"]
    if institutions:
        entry["institution"] = ", ".join(institutions)
    if locations:
        entry["location"] = ", ".join(locations)
    if leftovers:
        entry["details"] = [", ".join(leftovers), *entry["details"]]

    entry["level"] = level or _LEVEL_OF_BOARD.get(board or "")
    built = EducationEntry(**entry)
    if not built.structured():  # nothing recognised: keep the text exactly as written
        return EducationEntry(raw=raw, details=list(details or []))
    return built


def parse_education(lines: list[Line]) -> list[EducationEntry]:
    entries = [parse_entry(b.main, b.details) if b.main else EducationEntry(raw=" | ".join(b.details))
               for b in _blocks(lines)]
    for n, entry in enumerate(entries, start=1):
        entry.id = f"ed{n}"
    return entries
