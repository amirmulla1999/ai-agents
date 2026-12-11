"""Structured education: degree, field, institution, dates, CGPA or percentage, and Indian school boards."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from hirefinch.applications.answers import prepare_answer
from hirefinch.candidate import build_candidate
from hirefinch.domain import EducationEntry, Profile, ResumeDocument, education_from_json, highest_education
from hirefinch.resume.ats_test import compare
from hirefinch.resume.education import parse_education
from hirefinch.resume.parser import Line, parse_resume
from hirefinch.resume.render import render_resume
from hirefinch.services.resume_builder import prepare


def one(*lines: str) -> EducationEntry:
    entries = parse_education([Line(t) for t in lines])
    assert len(entries) == 1, entries
    return entries[0]


def test_indian_btech_with_cgpa():
    e = one("B.Tech in Computer Science and Engineering, Vellore Institute of Technology, 2016 - 2020, CGPA: 8.7/10")
    assert (e.level, e.degree, e.field) == ("bachelors", "B.Tech", "Computer Science and Engineering")
    assert e.institution == "Vellore Institute of Technology"
    assert (e.start, e.end, e.is_current) == (date(2016, 1, 1), date(2020, 1, 1), False)
    assert (e.score, e.scale) == (8.7, "cgpa_10")
    assert e.line() == "B.Tech, Computer Science and Engineering | Vellore Institute of Technology | 2016 - 2020 | CGPA 8.7/10"


def test_mba_with_percentage_and_city():
    e = one("MBA (Finance), Symbiosis Institute of Business Management, Pune | 2019 – 2021 | 78%")
    assert (e.level, e.degree, e.field) == ("masters", "MBA", "Finance")
    assert (e.institution, e.location) == ("Symbiosis Institute of Business Management", "Pune")
    assert (e.score, e.scale, e.date_text) == (78.0, "percent", "2019 – 2021")


@pytest.mark.parametrize("text,degree,board,score", [
    ("12th (HSC), Maharashtra State Board — 85.4% — 2016", "12th (HSC)", "Maharashtra State Board", 85.4),
    ("Class XII, CBSE, DAV Public School, Pune, 2016, 92%", "Class XII", "CBSE", 92.0),
    ("Higher Secondary (ISC), La Martiniere, 2015, Percentage: 88", "Higher Secondary", "ISC", 88.0),
])
def test_twelfth_with_board_and_marks(text, degree, board, score):
    e = one(text)
    assert (e.level, e.degree, e.board, e.score, e.scale) == ("class_12", degree, board, score, "percent")
    assert e.end is not None and str(e.end.year) in text


def test_tenth_named_only_by_its_board():
    e = one("ICSE, St. Xavier's High School, 2014, 91%")
    assert (e.level, e.degree, e.board, e.institution) == ("class_10", None, "ICSE", "St. Xavier's High School")
    assert e.line() == "Class X | St. Xavier's High School | ICSE | 2014 | 91%"


def test_us_gpa_still_studying():
    e = one("Master's degree in Data Science, Stanford University, Expected 2025, GPA 3.8")
    assert (e.degree, e.field, e.scale, e.score, e.is_current, e.date_text) == (
        "Master's degree", "Data Science", "cgpa_4", 3.8, True, "Expected 2025")


def test_section_splits_into_entries_and_keeps_detail_lines():
    entries = parse_education([Line(t) for t in (
        "B.Tech, Computer Science  |  2016 – 2020",
        "IIT Bombay, Mumbai  |  CGPA 8.4/10",
        "Relevant coursework: Algorithms, Operating Systems",
        "Class XII (CBSE), 92%",
        "Delhi Public School  |  2016",
    )])
    assert [(e.level, e.institution) for e in entries] == [("bachelors", "IIT Bombay"), ("class_12", "Delhi Public School")]
    assert entries[0].location == "Mumbai" and entries[0].details == ["Relevant coursework: Algorithms, Operating Systems"]
    assert (entries[1].board, entries[1].degree, entries[1].field) == ("CBSE", "Class XII", None)
    assert [e.id for e in entries] == ["ed1", "ed2"]


def test_text_the_parser_cannot_place_is_kept():
    assert one("Some self-study of note").line() == "Some self-study of note"
    e = one("B.Sc Physics, Fergusson College, 2012, First class with distinction")
    assert (e.degree, e.field, e.institution) == ("B.Sc", "Physics", "Fergusson College")
    assert "First class with distinction" in " ".join(e.lines())


def test_an_old_document_with_plain_lines_still_loads_and_prints_the_same():
    old = {"education": ["B.E. Computer Engineering, Pune University, 2021"], "certifications": []}
    doc = ResumeDocument.model_validate(old)
    assert doc.education[0].raw == old["education"][0] and not doc.education[0].structured()
    assert doc.education_lines() == old["education"]
    assert "Pune University" in doc.full_text()
    assert ResumeDocument.model_validate(doc.model_dump(mode="json")) == doc
    assert highest_education(doc.education) == old["education"][0]
    assert [e.raw for e in education_from_json(["x", {"degree": "MBA", "level": "masters"}, {"score": 5}])] == ["x", ""]


def test_score_must_fit_its_scale():
    with pytest.raises(ValidationError):
        EducationEntry(degree="B.Tech", score=11, scale="cgpa_10")
    with pytest.raises(ValidationError):
        EducationEntry(degree="B.Tech", score=8)
    assert EducationEntry(degree="B.Tech", score=96.5, scale="percent").score_text() == "96.5%"


def test_highest_qualification_answers_the_form_question():
    doc = ResumeDocument(education=[
        EducationEntry(level="class_12", degree="Class XII", board="CBSE"),
        EducationEntry(level="masters", degree="MBA", field="Finance"),
        EducationEntry(level="bachelors", degree="B.Com"),
    ])
    candidate = build_candidate(doc, Profile(), today=date(2026, 9, 1))
    answer = prepare_answer("What is your highest qualification?", Profile(), candidate)
    assert answer.answer == "MBA, Finance" and answer.source == "resume"


def test_degree_requirement_reads_the_fields():
    cs = ResumeDocument(education=[EducationEntry(level="bachelors", degree="B.Tech", field="Computer Science")])
    mba = ResumeDocument(education=[EducationEntry(level="masters", degree="MBA", field="Marketing")])
    assert build_candidate(cs, Profile(), today=date(2026, 9, 1)).has_cs_degree
    assert not build_candidate(mba, Profile(), today=date(2026, 9, 1)).has_cs_degree


def test_rendered_files_print_and_read_back_the_fields(tmp_path: Path, resume_doc: ResumeDocument):
    resume_doc.education = [
        EducationEntry(level="bachelors", degree="B.Tech", field="Computer Science", institution="IIT Bombay",
                       location="Mumbai", start=date(2016, 7, 1), end=date(2020, 5, 1), score=8.4, scale="cgpa_10",
                       details=["Relevant coursework: Algorithms, Operating Systems"]),
        EducationEntry(level="class_12", degree="Class XII", institution="Delhi Public School", board="CBSE",
                       end=date(2016, 3, 1), score=92, scale="percent"),
        EducationEntry(raw="Diploma in French, Alliance Française, 2015"),
    ]
    assert resume_doc.education_lines()[:2] == [
        "B.Tech, Computer Science | IIT Bombay, Mumbai | 2016 – 2020 | CGPA 8.4/10",
        "Relevant coursework: Algorithms, Operating Systems",
    ]
    docx, pdf = tmp_path / "r.docx", tmp_path / "r.pdf"
    render_resume(resume_doc, docx, pdf)
    for path in (docx, pdf):
        _, read = parse_resume(path.read_bytes(), path.name)
        got = [(e.level, e.degree, e.institution, e.board, e.score, e.scale, e.end.year if e.end else None) for e in read.education]
        assert got == [("bachelors", "B.Tech", "IIT Bombay", None, 8.4, "cgpa_10", 2020),
                       ("class_12", "Class XII", "Delhi Public School", "CBSE", 92.0, "percent", 2016),
                       ("diploma", "Diploma", "Alliance Française", None, None, None, 2015)], path.name
        assert read.education[2].field == "French"
        assert read.education[0].details == ["Relevant coursework: Algorithms, Operating Systems"]
        assert all(f["ok"] for f in compare(resume_doc, read) if f["fact"].startswith("Education")), path.name


def test_builder_tidies_entries_and_checks_dates():
    doc = prepare(ResumeDocument.model_validate({"education": [
        "  B.E.   Computer Engineering, Pune University, 2021 ",
        {"degree": "  MBA ", "field": "", "institution": "IIM  Ahmedabad", "level": "masters"},
        {"degree": "", "details": ["  "]},
    ]}))
    assert [e.line() for e in doc.education] == ["B.E. Computer Engineering, Pune University, 2021", "MBA | IIM Ahmedabad"]
    assert doc.education[1].field is None and [e.id for e in doc.education] == ["ed1", "ed2"]
    with pytest.raises(Exception, match="end date is before the start date"):
        prepare(ResumeDocument(education=[EducationEntry(degree="B.Tech", start=date(2020, 1, 1), end=date(2016, 1, 1))]))
    with pytest.raises(Exception, match="too long"):
        prepare(ResumeDocument(education=[EducationEntry(degree="B" * 300)]))


async def test_builder_api_takes_structured_education(client):
    doc = {
        "contact": {"name": "Riya Sharma", "email": "riya.sharma@example.com"},
        "experience": [{"id": "", "title": "Software Engineer", "company": "Example Bank", "start": "2021-06-01",
                        "is_current": True, "bullets": [{"id": "", "text": "Built a payment events pipeline"}]}],
        "education": [
        {"level": "bachelors", "degree": "B.E.", "field": "Computer Engineering", "institution": "Pune University",
         "start": "2017-06-01", "end": "2021-05-01", "score": 8.1, "scale": "cgpa_10"},
        {"level": "class_12", "degree": "HSC", "board": "Maharashtra State Board", "end": "2017-03-01", "score": 84, "scale": "percent"},
    ]}
    pdf = await client.post("/api/resume-builder/preview", json=doc)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    saved = await client.post("/api/resume-builder/save", json=doc)
    assert saved.status_code == 201, saved.text
    stored = saved.json()["document"]["education"]
    assert [(e["degree"], e["score"], e["scale"]) for e in stored] == [("B.E.", 8.1, "cgpa_10"), ("HSC", 84, "percent")]
    bad = await client.post("/api/resume-builder/preview", json={**doc, "education": [{"degree": "B.E.", "score": 12, "scale": "cgpa_10"}]})
    assert bad.status_code == 422
