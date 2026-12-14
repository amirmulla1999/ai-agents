"""Parse a PDF or DOCX resume into a ``ResumeDocument``.

Both formats are first reduced to lines (bullets marked), then one section parser handles them.
The parse is heuristic, so it reports warnings and you can correct it in the UI; the corrected
structure, not the guess, then becomes the source of truth for tailoring.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..domain import Bullet, Contact, ExperienceEntry, ExtraSection, ProjectEntry, ResumeDocument, SkillGroup
from ..text import clean_whitespace

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_MAX_DOCX_UNCOMPRESSED = 50 * 1024 * 1024


class ResumeParseError(ValueError):
    pass


@dataclass
class Line:
    text: str
    bullet: bool = False


# ---------------------------------------------------------------- file → lines

_BULLET_CHARS = "•●▪◦■□➢►–-*\x7f"
_BULLET_RE = re.compile(rf"^\s*[{re.escape(_BULLET_CHARS)}]\s+")
# Only unambiguous page furniture: "... Page 2 of 3", a bare "Page 2", or a "(continued)" line.
_PAGE_FURNITURE = re.compile(r"\bpage\s+\d+\s+of\s+\d+\s*$|^\s*page\s+\d+\s*$|\(continued\)\s*$", re.IGNORECASE)


def detect_format(data: bytes, filename: str) -> str:
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    if sum(i.file_size for i in zf.infolist()) > _MAX_DOCX_UNCOMPRESSED:
                        raise ResumeParseError("DOCX expands to an unreasonable size")
                    return "docx"
        except zipfile.BadZipFile as exc:
            raise ResumeParseError("file is not a valid DOCX") from exc
    raise ResumeParseError(f"{filename}: only PDF and DOCX resumes are supported")


def pdf_lines(data: bytes) -> list[Line]:
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ResumeParseError("encrypted PDFs are not supported")
        pages = [page_text(page) for page in reader.pages[:10]]
    except pypdf.errors.PdfReadError as exc:
        raise ResumeParseError(f"could not read PDF: {exc}") from exc
    return _text_lines("\n".join(_drop_running_lines(pages)))


def page_text(page) -> str:  # noqa: ANN001
    """The page's text in reading order. A two-column page (a sidebar beside the main column) is read one
    column at a time; pypdf alone reads straight across, mixing the columns line by line."""
    try:
        layout = page.extract_text(extraction_mode="layout")
    except Exception:  # layout mode is newer and stricter: fall back to the plain reading
        layout = ""
    if layout and (columns := split_columns(layout)) is not None:
        return columns
    plain = page.extract_text() or ""
    return _unglued(plain, layout) if layout else plain


def _unglued(plain: str, layout: str) -> str:
    """``plain``, unless it glued separate lines together: the line breaks of plain reading depend on the
    pypdf version and the font (pypdf 7 reads a large name and the contact line under it as one line,
    "Riya Sharmariya.sharma@…"). Layout reading places lines by their position on the page, so when it has
    exactly the same text but more lines, its lines are used, with the gaps of right-aligned text closed."""
    lines = [" ".join(ln.split()) for ln in layout.split("\n") if ln.strip()]
    if "".join(plain.split()) != "".join("".join(lines).split()):
        return plain  # not the same text in the same order: keep the usual reading
    if len(lines) > len([ln for ln in plain.split("\n") if ln.strip()]):
        return "\n".join(lines)
    return plain


_GAP = re.compile(r"\S( {3,})(?=\S)")


def split_columns(layout: str) -> str | None:
    """Two columns in ``layout`` text (pypdf's layout mode keeps horizontal positions), read left column
    then right column; ``None`` when the page is not in two columns.

    The gutter is where text most often starts again after a wide gap. The page counts as two columns
    only if at least three lines have text on both sides of it and a section heading sits right of it:
    a single column with right-aligned dates has the first but never the second. Lines that cross the
    gutter (a full-width name or contact line) are kept in place and split the page into bands; each
    band is read left then right."""
    lines = layout.split("\n")
    starts: Counter[int] = Counter()
    for ln in lines:
        if m := _GAP.search(ln):
            starts[m.end(1)] += 1
        elif ln.strip() and len(ln) - len(ln.lstrip()) >= 12:  # text only in the right column
            starts[len(ln) - len(ln.lstrip())] += 1
    if not starts:
        return None
    width = max(len(ln) for ln in lines)
    # A bullet glyph shifts a line's text by a character or two, so neighbours count towards a start.
    gutter = max(starts, key=lambda x: sum(starts[x + d] for d in range(-1, 3)))
    if not 0.2 * width <= gutter <= 0.8 * width:
        return None
    cut = gutter - 2

    def fits(ln: str) -> bool:  # nothing crosses the gutter
        return not ln[cut:gutter].strip()

    both = sum(1 for ln in lines if fits(ln) and ln[:cut].strip() and ln[cut:].strip())
    right_heading = any(fits(ln) and _heading(Line(ln[cut:].strip())) for ln in lines)
    if both < 3 or not right_heading:
        return None
    out: list[str] = []
    left: list[str] = []
    right: list[str] = []
    for ln in lines:
        if not ln.strip():
            continue
        if fits(ln):
            if ln[:cut].strip():
                left.append(ln[:cut].strip())
            if ln[cut:].strip():
                right.append(ln[cut:].strip())
        else:
            out += left + right + [ln.strip()]
            left, right = [], []
    return "\n".join(out + left + right)


OCR_PAGES = 5
OCR_TIMEOUT = 90  # seconds per program run


def ocr_available() -> bool:
    return bool(shutil.which("pdftoppm") and shutil.which("tesseract"))


def ocr_pdf_lines(data: bytes) -> list[Line]:
    """Text of a scanned (image-only) PDF, read with Tesseract on this machine: nothing leaves it. The
    first ``OCR_PAGES`` pages are rendered with poppler at 300 dpi, each program run is time-limited,
    and the files live in a private temporary folder that is removed afterwards."""
    if not ocr_available():
        raise ResumeParseError("no text found; this looks like a scanned PDF, and reading scans is not installed here")
    with tempfile.TemporaryDirectory(prefix="hirefinch-ocr-") as tmp:
        folder = Path(tmp)
        (folder / "in.pdf").write_bytes(data)
        try:
            subprocess.run(["pdftoppm", "-r", "300", "-gray", "-png", "-l", str(OCR_PAGES), "in.pdf", "page"],
                           cwd=folder, check=True, capture_output=True, timeout=OCR_TIMEOUT)
            pages = [subprocess.run(["tesseract", image.name, "stdout", "-l", "eng"], cwd=folder, check=True,
                                    capture_output=True, timeout=OCR_TIMEOUT).stdout.decode("utf-8", "replace")
                     for image in sorted(folder.glob("page*.png"))]
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise ResumeParseError("could not read this scanned PDF; upload the original document instead") from exc
    return _text_lines("\n".join(_drop_running_lines(pages)))


def _drop_running_lines(pages: list[str]) -> list[str]:
    """Remove a running header or footer (name and email repeated at the top of every page) from pages 2+.

    Only a line that is among the first or last two lines of every page counts; the first page keeps it,
    so contact details are still read once."""
    if len(pages) < 2:
        return pages
    split = [[ln.strip() for ln in page.split("\n") if ln.strip()] for page in pages]

    def edges(lines: list[str]) -> set[str]:
        return set(lines[:2] + lines[-2:])

    running = set.intersection(*(edges(lines) for lines in split)) if all(split) else set()
    running = {ln for ln in running if _heading(Line(ln)) is None}  # never drop a section heading
    if not running:
        return pages
    return [pages[0]] + ["\n".join(ln for ln in lines if ln not in running) for lines in split[1:]]


def _text_lines(text: str) -> list[Line]:
    out: list[Line] = []
    orphan_bullet = False
    for raw in text.replace("\r", "").split("\n"):
        if not raw.strip():
            continue
        if _PAGE_FURNITURE.search(raw):  # page footers and "(continued)" lines are not content
            continue
        if raw.strip() in _BULLET_CHARS:  # some PDF generators put the glyph on its own line
            orphan_bullet = True
            continue
        bullet = bool(_BULLET_RE.match(raw)) or orphan_bullet
        orphan_bullet = False
        line = _BULLET_RE.sub("", raw) if bullet else raw
        line = clean_whitespace(line)
        if line:
            out.append(Line(line, bullet))
    return out


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _docx_paragraph_lines(paragraph) -> list[Line]:  # noqa: ANN001 - python-docx Paragraph
    """A paragraph's own text, then any text boxes anchored in it (often a sidebar with contact details)."""
    out: list[Line] = []
    text = paragraph.text
    if text.strip():
        ppr = paragraph._p.pPr
        numbered = ppr is not None and ppr.numPr is not None
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        bullet = numbered or "list" in style.lower() or bool(_BULLET_RE.match(text))
        text = _BULLET_RE.sub("", text) if _BULLET_RE.match(text) else text
        # Tabs separate a title from its dates; keep them visible as a separator.
        out.append(Line(clean_whitespace(text.replace("\t", "  |  ")), bullet))
    for box in paragraph._p.iter(f"{_W}txbxContent"):
        if any(a.tag == _MC_FALLBACK for a in box.iterancestors()):
            continue  # the same box is stored twice (modern + fallback); read it once
        for p in box.iter(f"{_W}p"):
            box_text = "".join(t.text or "" for t in p.iter(f"{_W}t"))
            if box_text.strip():
                numbered = p.find(f"{_W}pPr/{_W}numPr") is not None
                bullet = numbered or bool(_BULLET_RE.match(box_text))
                out.append(Line(clean_whitespace(_BULLET_RE.sub("", box_text)), bullet))
    return out


def _docx_block_lines(container) -> list[Line]:  # noqa: ANN001 - a Document, cell, header or footer
    """Paragraphs and tables in reading order. A layout table (columns of paragraphs) is read cell by cell; a
    small data table (one value per cell) is read a row at a time as "a | b | c"."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    out: list[Line] = []
    element = container.element.body if hasattr(container, "element") and hasattr(container.element, "body") \
        else container._element
    for child in element.iterchildren():
        if child.tag == f"{_W}p":
            out.extend(_docx_paragraph_lines(Paragraph(child, container)))
        elif child.tag == f"{_W}tbl":
            table = Table(child, container)
            for row in table.rows:
                cells = list(dict.fromkeys(row.cells))  # merged cells repeat
                layout = any(len([p for p in c.paragraphs if p.text.strip()]) > 1 or c.tables for c in cells)
                if layout:
                    for cell in cells:
                        out.extend(_docx_block_lines(cell))
                else:
                    texts = [clean_whitespace(c.text) for c in cells if c.text.strip()]
                    if texts:
                        out.append(Line(" | ".join(dict.fromkeys(texts))))
    return out


def docx_lines(data: bytes) -> list[Line]:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several unrelated types for corrupt files
        raise ResumeParseError(f"could not read DOCX: {exc}") from exc
    try:
        body = _docx_block_lines(document)
        # Contact details in the page header or footer are skipped by many ATS parsers; read them first so they
        # land in the header. Footers are read only for contact details, never for page numbers or notes.
        top: list[Line] = []
        seen: set[str] = set()
        for section in document.sections:
            for part, contact_only in ((section.first_page_header, False), (section.header, False),
                                       (section.first_page_footer, True), (section.footer, True)):
                if part is None or part.is_linked_to_previous:
                    continue
                for line in _docx_block_lines(part):
                    if line.text in seen or _PAGE_FURNITURE.search(line.text):
                        continue
                    if contact_only and not (_EMAIL.search(line.text) or _PHONE.search(line.text)
                                             or _LINK.search(line.text)):
                        continue
                    seen.add(line.text)
                    top.append(line)
    except Exception as exc:  # malformed XML inside an otherwise valid package
        raise ResumeParseError(f"could not read DOCX: {exc}") from exc
    body_texts = {line.text for line in body}
    return [line for line in top if line.text not in body_texts] + body


def extract_lines(data: bytes, filename: str) -> tuple[str, list[Line]]:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ResumeParseError("resume files must be 5 MB or smaller")
    fmt = detect_format(data, filename)
    return fmt, pdf_lines(data) if fmt == "pdf" else docx_lines(data)


def resume_text(data: bytes, filename: str) -> str:
    return "\n".join(line.text for line in extract_lines(data, filename)[1])


# ---------------------------------------------------------------- sections

_HEADINGS = {
    "header": ("contact", "contact information", "contact details", "contact info"),
    "summary": ("summary", "professional summary", "profile", "profile summary", "about", "about me", "objective",
                "career objective", "career summary", "professional profile", "executive summary", "career profile",
                "summary of qualifications", "professional overview"),
    "skills": ("skills", "technical skills", "core skills", "key skills", "core competencies", "technical expertise",
               "skills & tools", "technologies", "skill set", "skillset", "it skills", "technical proficiency",
               "areas of expertise", "tools & technologies", "tools and technologies", "technical skills & tools"),
    "experience": ("experience", "professional experience", "work experience", "employment history", "employment",
                   "work history", "career history", "relevant experience", "internships", "internship",
                   "work experience & internships", "experience & internships", "professional background",
                   "employment details", "industrial experience"),
    "projects": ("projects", "key projects", "personal projects", "selected projects", "notable projects",
                 "academic projects", "major projects", "project details", "projects undertaken"),
    "education": ("education", "academic background", "education & training", "education and training",
                  "academics", "qualifications", "academic qualifications", "academic qualification",
                  "educational qualifications", "educational qualification", "education details",
                  "academic details", "academic credentials", "scholastic record"),
    "certifications": ("certifications", "certificates", "licenses & certifications", "certifications & training",
                       "training & certifications", "licenses and certifications", "courses & certifications",
                       "certifications & courses", "trainings", "training", "professional certifications"),
}
_HEADING_LOOKUP = {name: section for section, names in _HEADINGS.items() for name in names}
# Sections we keep but do not interpret. Listed by name so that, for example, "Volunteer Experience" is not
# read as work experience and an Indian resume's "Personal Details" or "Declaration" does not run on into the
# section before it.
_OTHER_HEADINGS = ("achievements", "awards", "publications", "languages", "interests", "volunteering",
                   "honors & awards", "additional information", "hobbies", "accomplishments", "awards & achievements",
                   "achievements & awards", "honors", "honours", "volunteer experience", "leadership",
                   "extra-curricular activities", "extracurricular activities", "co-curricular activities",
                   "positions of responsibility", "strengths", "personal details", "personal information",
                   "personal profile", "personal data", "declaration", "languages known", "hobbies & interests",
                   "interests & hobbies", "references", "patents", "conferences", "memberships",
                   "professional memberships", "soft skills")


# Headings people word their own way ("CORE TECHNICAL SKILLS", "RELEVANT WORK EXPERIENCE:"), recognised by
# their last word. A job title such as "Head of Customer Experience" or a project called "Order History"
# must not start a section, so this needs ALL CAPS or a trailing ":"; only skills-style endings, which
# job titles never use, are also accepted in Title Case ("Core Technical Skills").
_HEADING_ENDINGS = (
    ("skills", "skills", True), ("competencies", "skills", True), ("expertise", "skills", True),
    ("tech stack", "skills", True), ("technologies", "skills", False),
    ("experience", "experience", False), ("employment", "experience", False),
    ("projects", "projects", False), ("education", "education", False), ("qualifications", "education", False),
    ("certifications", "certifications", False), ("certificates", "certifications", False),
    ("summary", "summary", False), ("objective", "summary", False),
)


def _heading_style(text: str) -> str | None:
    """"strong" (ALL CAPS or ends with ':'), "title" (Title Case), or None for an ordinary line."""
    words = text.rstrip(":").split()
    if not 1 <= len(words) <= 5:
        return None
    letters = [c for c in text if c.isalpha()]
    if text.endswith(":") or (letters and all(c.isupper() for c in letters)):
        return "strong"
    if all(w[0].isupper() or w.lower() in ("and", "&", "of", "the") for w in words if w[0].isalpha()):
        return "title"
    return None


def _heading(line: Line) -> str | None:
    if line.bullet or len(line.text) > 45:
        return None
    key = re.sub(r"[:\s]+$", "", line.text).strip().lower()
    if key in _HEADING_LOOKUP:
        return _HEADING_LOOKUP[key]
    if key in _OTHER_HEADINGS:
        return "other:" + line.text.strip().rstrip(":").title()
    if style := _heading_style(line.text.strip()):
        tail = " ".join(re.sub(r"[^a-z& ]+", " ", key).split()[-2:])
        for ending, section, title_ok in _HEADING_ENDINGS:
            if tail.endswith(ending) and (style == "strong" or title_ok):
                return section
    return None


# ---------------------------------------------------------------- dates

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
# "Jan 2020", "Jan. 2020", "Jan-2020", "January, 2020", "Jan'20", "Jan ’20", "01/2020", "01-2020", "01.2020", "2020".
_POINT = rf"(?:{_MONTH}\.?(?:[\s,-]+\d{{4}}|\s*['’]\s?\d{{2}}\b)|\d{{1,2}}[/.-]\d{{4}}|\d{{4}})"
_END = rf"(?:{_POINT}|present|current(?:ly)?|now|till\s+(?:date|now|present)|to\s+date|to\s+present|ongoing|today|date)"
DATE_RANGE_RE = re.compile(
    rf"(?<![\w/.-])(?P<start>{_POINT})\s*(?:–|—|-|−|to|till|until)\s*(?P<end>{_END})(?![\w/])", re.IGNORECASE)
# "Since Jan 2020" / "From 03/2021" with no end: a current role.
SINCE_RE = re.compile(rf"\b(?:since|from)\s+(?P<start>{_POINT})(?![\w/])(?!\s*(?:–|—|-|to|till|until)\s*\w)",
                      re.IGNORECASE)
# "(2 yrs 3 mos)", "(1 year)", "· 8 months": durations printed next to the dates, not part of any field.
_DURATION = re.compile(r"\(?\s*\d+\+?\s*(?:yrs?|years?|mos?|months?)(?:\s*,?\s*\d+\s*(?:mos?|months?))?\s*\)?",
                       re.IGNORECASE)


def parse_point(text: str) -> date | None:
    text = text.strip().lower().rstrip(".")
    if m := re.fullmatch(rf"({_MONTH})\.?[\s,-]+(\d{{4}})", text):
        return date(int(m.group(2)), _MONTHS[m.group(1)[:3]], 1)
    if m := re.fullmatch(rf"({_MONTH})\.?\s*['’]\s?(\d{{2}})", text):  # "Jan '20": this century unless in the future
        year = 2000 + int(m.group(2))
        return date(year if year <= date.today().year + 1 else year - 100, _MONTHS[m.group(1)[:3]], 1)
    if m := re.fullmatch(r"(\d{1,2})[/.-](\d{4})", text):
        month = int(m.group(1))
        return date(int(m.group(2)), month, 1) if 1 <= month <= 12 else None
    if m := re.fullmatch(r"(\d{4})", text):
        year = int(m.group(1))
        return date(year, 1, 1) if 1950 <= year <= date.today().year + 1 else None
    return None


def _dates(text: str) -> tuple[re.Match[str] | None, date | None, date | None, bool]:
    """The date span on a line: (match, start, end, is_current). "Since Jan 2021" is a current role."""
    if m := DATE_RANGE_RE.search(text):
        start, end = parse_point(m.group("start")), parse_point(m.group("end"))
        end_text = m.group("end").strip().lower()
        # Only a word such as "Present" makes a role current, not an end date that failed to parse.
        return m, start, end, end is None and not end_text[:1].isdigit() and not re.match(_MONTH, end_text)
    if m := SINCE_RE.search(text):
        return m, parse_point(m.group("start")), None, True
    return None, None, None, False


def _has_dates(text: str) -> bool:
    return bool(DATE_RANGE_RE.search(text) or SINCE_RE.search(text))


# Words that mark an employer rather than a job title ("Infosys Ltd", "Acme Technologies Pvt. Ltd.").
_COMPANY_WORDS = re.compile(
    r"\b(?:pvt|private|ltd|limited|llp|llc|inc|corp(?:oration)?|co\.|company|gmbh|plc|technologies|technology|"
    r"solutions|systems|services|software|consult(?:ing|ancy|ants)|infotech|labs|bank|group|industries|enterprises|"
    r"university|institute|college|hospital|agency|studios?)\b\.?", re.IGNORECASE)
_TITLE_WORDS = re.compile(
    r"\b(?:engineer|developer|analyst|manager|intern|lead|architect|consultant|designer|scientist|associate|"
    r"specialist|administrator|officer|executive|director|head|tester|programmer|trainee|coordinator|"
    r"representative|assistant|technician|accountant|advisor|president|vp|founder|owner|sde|qa)\b", re.IGNORECASE)


def _split_title_company(text: str) -> list[str]:
    """Split a one-line role heading into parts: "Title | Company", "Title at Company", "Title – Company"."""
    parts = [p.strip() for p in re.split(r"\s+\|\s+", text) if p.strip()]
    if len(parts) == 1:
        # "at"/"@" needs a job title before it; a dash needs an employer after it ("Engineer – Backend" is a title).
        for pattern, needs_title in ((r"\s+(?:at|@)\s+", True), (r"\s+[–—]\s+", False), (r"\s+-\s+", False)):
            pieces = [p.strip() for p in re.split(pattern, text, maxsplit=1) if p.strip()]
            if len(pieces) == 2 and (_TITLE_WORDS.search(pieces[0]) if needs_title else _COMPANY_WORDS.search(pieces[1])):
                return pieces
        # "Programme Manager, Some Trust (a nonprofit, 40 staff)": a comma after a job title, then an employer.
        # Only when the rest names no job title and looks like an employer (a company word, or a description
        # in brackets): "Software Engineer, Backend" stays one title.
        pieces = [p.strip() for p in text.split(", ", 1) if p.strip()]
        if (len(pieces) == 2 and _TITLE_WORDS.search(pieces[0]) and not _TITLE_WORDS.search(pieces[1])
                and (_COMPANY_WORDS.search(pieces[1]) or re.search(r"\w\s*\(.+\)", pieces[1]))):
            return pieces
    return parts


def _strip_separators(text: str) -> str:
    return re.sub(r"^[\s|·,–—-]+|[\s|·,–—-]+$", "", text)


# ---------------------------------------------------------------- parser


def _single_item(text: str) -> bool:
    """A short line with no list separators: one skill on its own line."""
    return 0 < len(text.strip()) <= 30 and not re.search(r"[,;|•·▪:]", text)


def _is_continuation(previous: str, line: Line) -> bool:
    """A wrapped line of the previous bullet, rather than a new entry heading."""
    if line.bullet:
        return False
    # A line carrying a date range ("Associate Engineer  Nov 2022 – Jan 2024") starts a new role, even
    # when the bullet before it wrapped without a full stop. Bullets rarely contain a full date range.
    if _has_dates(line.text) and not line.text[0].islower() and len(line.text) <= 120:
        return False
    first = line.text[0]
    return not re.search(r"[.!?;:)\]]$", previous.strip()) or first.islower() or first.isdigit() or first in ",;)&"


# Two sentences on one line ("... since 02/2024. Earlier worked ..."), but not an abbreviation ("Pvt. Ltd.").
_SENTENCE_BREAK = re.compile(r"(?<![A-Z])(?<!\bPvt)(?<!\bLtd)(?<!\bInc)(?<!\bCo)(?<!\bCorp)(?<!\bSr)(?<!\bJr)(?<!\bNo)(?<!\bSt)\. [A-Z][a-z]")


def _is_note(text: str) -> bool:
    """A full sentence under a role heading (ends with a full stop or holds a semicolon), not a heading."""
    stripped = text.strip()
    if len(stripped.split()) < 6:
        return False
    return stripped.endswith(".") or "; " in stripped or bool(_SENTENCE_BREAK.search(stripped))


def _split_list(value: str) -> list[str]:
    items, depth, current = [], 0, []
    for ch in value:
        depth += ch == "("
        depth -= ch == ")"
        if ch in ",;" and depth <= 0:
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    items.append("".join(current))
    return [i.strip().rstrip(".") for i in items if i.strip()]


def _is_tech_line(text: str) -> bool:
    parts = [p.strip() for p in re.split(r"\s+[·|]\s+", text) if p.strip()]
    return len(parts) >= 3 and sum(len(p.split()) for p in parts) / len(parts) <= 4


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# "+91 98765 43210", "(+91) 98765-43210", "+1 (415) 555-0100", "098765 43210".
_PHONE_RE = re.compile(r"(?<![\w/])(?:\(?\+\d{1,3}\)?[\s.-]*)?(?:\(\d{2,5}\)[\s.-]*)?\d[\d\s.-]{5,}\d(?![\w/])")


class _Phone:
    """A phone number has 9 to 15 digits; this keeps "2019 - 2020" or a pincode from being read as one."""

    @staticmethod
    def search(text: str) -> re.Match[str] | None:
        for m in _PHONE_RE.finditer(text):
            digits = sum(c.isdigit() for c in m.group(0))
            if 9 <= digits <= 15 and not DATE_RANGE_RE.fullmatch(m.group(0).strip()):
                return m
        return None


_PHONE = _Phone()
_LINK = re.compile(r"linkedin\.com|github\.com|gitlab\.com|behance\.net|dribbble\.com|medium\.com|"
                   r"kaggle\.com|leetcode\.com|stackoverflow\.com|https?://|www\.|\b[\w-]+\.(?:dev|io|me)\b", re.I)
_CV_TITLES = {"resume", "résumé", "curriculum vitae", "cv", "bio data", "bio-data", "biodata", "profile",
              "my resume", "resume of"}


def _is_cv_title(text: str) -> bool:
    return text.strip().strip(":").lower() in _CV_TITLES


def _clean_phone(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" .-")


class _Parser:
    def __init__(self, lines: list[Line]) -> None:
        self.lines = lines
        self.doc = ResumeDocument()

    def run(self) -> ResumeDocument:
        sections: list[tuple[str, list[Line]]] = [("header", [])]
        for line in self.lines:
            if heading := _heading(line):
                # A "Contact" heading (often in a sidebar) adds to the header rather than starting a section.
                sections.append(("header_more", []) if heading == "header" else (heading, []))
                self._heading_text = line.text.strip().rstrip(":")
                if heading == "skills":
                    sections[-1][1].append(Line(f"\x00{self._heading_text}"))  # names the section's ungrouped items
            else:
                sections[-1][1].append(line)
        header = [ln for name, body in sections if name in ("header", "header_more") for ln in body]
        sections = [("header", header)] + [(n, b) for n, b in sections if n not in ("header", "header_more")]
        for name, body in sections:
            handler = getattr(self, f"_{name}", None)
            if name.startswith("other:"):
                self.doc.extra_sections.append(ExtraSection(title=name[6:], lines=[ln.text for ln in body]))
            elif handler is not None:
                handler(body)
        self._check()
        return self.doc

    def _header(self, body: list[Line]) -> None:
        contact = Contact()
        rest: list[str] = []
        named = False
        for line in body:
            text = line.text
            email = _EMAIL.search(text)
            phone = _PHONE.search(text)
            if not named and _is_cv_title(text):
                continue  # "RESUME", "Curriculum Vitae": a title, not the person's name
            if not named and not email and not phone and not _LINK.search(text):
                contact.name = _strip_separators(re.sub(r"^(?:name)\s*[:\-]\s*", "", text, flags=re.I))
                named = True
                continue
            if email or phone or _LINK.search(text):
                if not named:  # "Jane Doe | jane@example.com | +91 ..." on one line
                    first = _strip_separators(re.split(r"\s*[|•·]\s*", text)[0])
                    if first and not _EMAIL.search(first) and not _PHONE.search(first) and not _LINK.search(first) \
                            and len(first.split()) <= 5:
                        contact.name = first
                        text = text[text.index(first) + len(first):]
                    named = True
                contact.email = contact.email or (email.group(0) if email else None)
                contact.phone = contact.phone or (_clean_phone(phone.group(0)) if phone else None)
                for part in re.split(r"\s*[|•·]\s*|\s{3,}", text):
                    part = re.sub(r"^(?:e-?mail|phone|mobile|mob|tel|contact|address|location|linkedin|github|"
                                  r"portfolio|website)\s*[:\-]\s*", "", part.strip(), flags=re.I)
                    if not part:
                        continue
                    if _LINK.search(part):
                        if part not in contact.links:
                            contact.links.append(part)
                    elif not contact.location and not _EMAIL.search(part) and not _PHONE.search(part) \
                            and not re.search(r"\d{6,}", part) and re.search(r"[A-Za-z]{3}", part):
                        contact.location = part
                continue
            if m := re.match(r"^(?:address|location|current location)\s*[:\-]\s*(.+)$", text, re.I):
                contact.location = contact.location or m.group(1).strip()
                continue
            rest.append(text)
        if rest:
            contact.headline = _strip_separators(" ".join(rest))
        self.doc.contact = contact

    def _summary(self, body: list[Line]) -> None:
        self.doc.summary = " ".join(filter(None, [self.doc.summary or "", *(ln.text for ln in body)]))

    def _skills(self, body: list[Line]) -> None:
        # Collect each group's text first: a long line wraps mid-item ("Apache" / "Kafka"), so a wrapped
        # line joins the previous one before the list is split into items.
        raw: list[list[str]] = []
        label = "Skills"
        last = ""
        for line in body:
            if line.text.startswith("\x00"):
                label = line.text[1:].title() if line.text[1:].isupper() else line.text[1:]
                if label.lower() in ("skills", "key skills", "technical skills", "core skills", "skill set"):
                    label = "Skills"
                continue
            if m := re.match(r"^([A-Za-z&/,+ .-]{2,40}):\s*(.+)$", line.text):
                raw.append([m.group(1).strip(), m.group(2).strip()])
            elif raw:
                # A bullet ("• Docker") is its own item, and so is a short line under another short one (a
                # sidebar lists one skill per line); any other line is the previous one wrapping.
                previous = raw[-1][1].rstrip()
                if line.bullet or previous.endswith((",", ";")) or (_single_item(last) and _single_item(line.text)):
                    raw[-1][1] = f"{previous.rstrip(',;')}, {line.text.strip()}"
                else:
                    raw[-1][1] = f"{previous} {line.text.strip()}"
            else:
                raw.append([label, line.text.strip()])
            last = line.text
        self.doc.skills += [SkillGroup(name=name, items=items) for name, text in raw
                           if (items := _split_list(re.sub(r"\s+[|•·▪]\s+", ", ", text)))]

    def _blocks(self, body: list[Line]) -> list[tuple[list[str], list[str]]]:
        """Group lines into (heading lines, bullet texts) blocks, joining wrapped bullet lines."""
        blocks: list[tuple[list[str], list[str]]] = []
        heading: list[str] = []
        bullets: list[str] = []
        for i, line in enumerate(body):
            # PDFs often put right-aligned dates in their own text block, so they come out on the line under
            # the title: a plain line followed by a short line of dates is a new role, not the bullet's tail.
            nxt = body[i + 1] if i + 1 < len(body) else None
            titled = nxt is not None and not nxt.bullet and len(nxt.text) <= 40 and _has_dates(nxt.text)
            if line.bullet:
                bullets.append(line.text)
            elif bullets and not titled and _is_continuation(bullets[-1], line):
                bullets[-1] = f"{bullets[-1]} {line.text}"
            elif heading and _is_note(line.text):
                # A sentence under a role heading ("Direct employee since 02/2024. Earlier worked on ... from
                # 06/2023 to 01/2024 ...") belongs to that role; its dates must not start a new role.
                bullets.append(line.text)
            else:
                # A new block starts after bullets, or at a second dated heading (entries without bullets).
                if bullets or (_has_dates(line.text) and any(_has_dates(h) for h in heading)):
                    blocks.append((heading, bullets))
                    heading, bullets = [], []
                heading.append(line.text)
        if heading or bullets:
            blocks.append((heading, bullets))
        return blocks

    def _experience(self, body: list[Line]) -> None:
        for n, (heading, bullets) in enumerate(self._blocks(body), start=1):
            title = company = location = None
            start = end = None
            is_current = False
            date_text = ""
            for i, text in enumerate(heading):
                m, line_start, line_end, line_current = _dates(text)
                if m is not None and start is None:
                    date_text = m.group(0).strip()
                    start, end, is_current = line_start, line_end, line_current
                    remainder = _strip_separators(_DURATION.sub(" ", text[: m.start()] + " " + text[m.end():]))
                    remainder = re.sub(r"\s{2,}", " ", remainder)
                    if remainder:
                        if title is None and i == 0:
                            # "Title | Company | Location  02/2024 – Present" on one line: split it into parts.
                            parts = _split_title_company(remainder)
                            title = parts[0]
                            if len(parts) > 1 and company is None:
                                company = parts[1]
                                location = location or (" | ".join(parts[2:]) or None)
                        elif company is None and title is not None and _COMPANY_WORDS.search(remainder):
                            company = remainder
                        else:
                            location = location or remainder
                    continue
                text = _strip_separators(_DURATION.sub(" ", text)) if _DURATION.fullmatch(text.strip()) is None else ""
                parts = _split_title_company(text) if text else []
                if not parts:
                    continue
                if title is None:
                    title = parts[0]
                    if len(parts) > 1:
                        company = parts[1]
                        location = location or (" | ".join(parts[2:]) or None)
                elif company is None:
                    company = parts[0]
                    if len(parts) > 1:
                        location = location or " | ".join(parts[1:])
                else:
                    location = location or text
            # "Infosys Ltd" above "Software Engineer": the company was written first.
            if title and company and not _TITLE_WORDS.search(title) and _TITLE_WORDS.search(company):
                title, company = company, title
            if (start is None and self.doc.experience and bullets
                    and (len(heading) == 1 or (len(heading) == 2 and heading[1].lstrip().startswith("|")))):
                # A one-line, undated sub-heading under a role ("EIQ360 Application Generator | Google ADK
                # agent") groups that role's bullets by project; it is not a job of its own.
                previous = self.doc.experience[-1]
                label = _strip_separators(heading[0].split(" | ")[0]).strip()
                start_index = len(previous.bullets) + 1
                previous.bullets.extend(
                    Bullet(id=f"{previous.id}b{start_index + k}", text=f"{label}: {t}" if label else t)
                    for k, t in enumerate(bullets)
                )
                continue
            if title is None and company is None:
                if bullets:
                    self.doc.warnings.append("experience bullets found without a job heading; check the experience section")
                continue
            entry = ExperienceEntry(
                id=f"e{n}",
                title=title or "",
                company=company or "",
                location=location,
                start=start,
                end=end,
                is_current=is_current,
                date_text=date_text,
                is_internship=bool(re.search(r"\bintern(ship)?\b", title or "", re.I)),
                bullets=[Bullet(id=f"e{n}b{i}", text=t) for i, t in enumerate(bullets, start=1)],
            )
            self.doc.experience.append(entry)

    def _projects(self, body: list[Line]) -> None:
        for n, (heading, bullets) in enumerate(self._blocks(body), start=1):
            if not heading:
                continue
            name, *rest = heading
            subtitle_parts, technologies = [], []
            for text in rest:
                if _is_tech_line(text) and not technologies:
                    technologies = [p.strip() for p in re.split(r"\s+[·|]\s+", text) if p.strip()]
                else:
                    subtitle_parts.append(text)
            self.doc.projects.append(
                ProjectEntry(
                    id=f"p{n}",
                    name=name,
                    subtitle=" ".join(subtitle_parts) or None,
                    technologies=technologies,
                    bullets=[Bullet(id=f"p{n}b{i}", text=t) for i, t in enumerate(bullets, start=1)],
                )
            )

    def _education(self, body: list[Line]) -> None:
        from .education import parse_education  # it builds on this module's dates

        self.doc.education += parse_education(body)

    def _certifications(self, body: list[Line]) -> None:
        self.doc.certifications += [ln.text for ln in body]

    def _check(self) -> None:
        doc = self.doc
        if not doc.contact.name:
            doc.warnings.append("could not find your name at the top of the resume")
        if not doc.contact.email:
            doc.warnings.append("no email address found in the header")
        if not doc.experience:
            doc.warnings.append("no experience section found")
        for entry in doc.experience:
            if entry.start is None:
                doc.warnings.append(f"no dates found for '{entry.title}'; experience totals will be incomplete")
            if not entry.company:
                doc.warnings.append(f"no company found for '{entry.title}'")
        if not doc.skills:
            doc.warnings.append("no skills section found")


def parse_resume(data: bytes, filename: str, *, ocr: bool = False) -> tuple[str, ResumeDocument]:
    """With ``ocr``, a PDF with no text (a scan) is read with Tesseract; see ``ocr_pdf_lines``."""
    fmt, lines = extract_lines(data, filename)
    scanned = not lines and fmt == "pdf"
    if scanned and ocr:
        lines = ocr_pdf_lines(data)
    if not lines:
        raise ResumeParseError("no text found even when reading the scan; upload the original document instead" if scanned and ocr
                               else "no text found; this looks like a scanned (image-only) PDF: upload the original "
                                    "document, or a PDF saved from Word or Google Docs")
    doc = _Parser(lines).run()
    if scanned:
        doc.warnings.insert(0, "read from a scanned PDF: check names, dates and numbers")
    return fmt, doc
