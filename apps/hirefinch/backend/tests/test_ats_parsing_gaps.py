"""ATS parsing gaps: date formats, Indian resume conventions, headers/footers and layout tables."""

from __future__ import annotations

import io
from datetime import date

import docx
import pytest

from hirefinch.resume.parser import (_drop_running_lines, _Parser, _text_lines, parse_point, parse_resume)


def parse(*lines: str):
    return _Parser(_text_lines("\n".join(lines))).run()


@pytest.mark.parametrize("text,start,end,current", [
    ("Jan-2020 to Dec-2021", date(2020, 1, 1), date(2021, 12, 1), False),
    ("Jan'20 – Present", date(2020, 1, 1), None, True),
    ("January, 2020 - till date", date(2020, 1, 1), None, True),
    ("01-2020 – 03-2022", date(2020, 1, 1), date(2022, 3, 1), False),
    ("06.2019 - 08.2021", date(2019, 6, 1), date(2021, 8, 1), False),
    ("2019 - till now", date(2019, 1, 1), None, True),
    ("Mar 2020 – Currently", date(2020, 3, 1), None, True),
    ("Since Jan 2021", date(2021, 1, 1), None, True),
    ("Sept 2018 until Feb 2020", date(2018, 9, 1), date(2020, 2, 1), False),
])
def test_date_formats_from_indian_and_global_resumes(text, start, end, current):
    doc = parse("JANE DOE", "jane@example.com", "EXPERIENCE", f"Software Engineer | Acme Corp | Pune  {text}",
                "• Built things.")
    entry = doc.experience[0]
    assert (entry.title, entry.company) == ("Software Engineer", "Acme Corp")
    assert (entry.start, entry.end, entry.is_current) == (start, end, current)


def test_implausible_years_are_not_dates():
    assert parse_point("1066") is None and parse_point("2999") is None and parse_point("2015") == date(2015, 1, 1)


def test_resume_title_line_is_not_the_name_and_contact_labels_are_read():
    doc = parse("CURRICULUM VITAE", "Rahul Verma", "Email: rahul.v@example.com | Mobile: (+91) 98765-43210",
                "Address: Pune, Maharashtra", "github.com/rahulv", "SKILLS", "Python, SQL")
    c = doc.contact
    assert c.name == "Rahul Verma"
    assert c.email == "rahul.v@example.com"
    assert c.phone == "(+91) 98765-43210"
    assert c.location == "Pune, Maharashtra"
    assert c.links == ["github.com/rahulv"]
    assert c.headline is None


def test_name_and_contact_on_one_line():
    doc = parse("Jane Doe | jane@example.com | +1 (415) 555-0100 | linkedin.com/in/janedoe", "SKILLS", "Go")
    assert doc.contact.name == "Jane Doe"
    assert doc.contact.phone == "+1 (415) 555-0100"
    assert doc.contact.links == ["linkedin.com/in/janedoe"]


def test_company_first_and_title_at_company_headings():
    doc = parse("JANE DOE", "jane@example.com", "WORK EXPERIENCE",
                "Infosys Ltd", "Senior Systems Engineer", "Jan 2019 – Dec 2021 (2 yrs 11 mos)", "• Ran batch jobs.",
                "Data Analyst at Acme Analytics  Feb 2022 – Present", "• Built dashboards.",
                "Backend Engineer – Payments", "Beta Technologies Pvt. Ltd.", "Mar 2018 – Dec 2018", "• Wrote APIs.")
    got = [(e.title, e.company, e.location) for e in doc.experience]
    assert got == [("Senior Systems Engineer", "Infosys Ltd", None),
                   ("Data Analyst", "Acme Analytics", None),
                   ("Backend Engineer – Payments", "Beta Technologies Pvt. Ltd.", None)]
    assert doc.experience[0].end == date(2021, 12, 1)


def test_indian_sections_do_not_run_into_education():
    doc = parse("PRIYA N", "priya@example.com", "EDUCATIONAL QUALIFICATIONS", "B.E. Computer Science, 2020, CGPA 8.4/10",
                "12th (CBSE), 2016, 91%", "PERSONAL DETAILS", "Date of Birth: 01/01/1998", "Languages Known: English, Hindi",
                "DECLARATION", "I hereby declare that the above information is true.")
    assert [e.raw for e in doc.education] == ["B.E. Computer Science, 2020, CGPA 8.4/10", "12th (CBSE), 2016, 91%"]
    assert (doc.education[0].degree, doc.education[0].score, doc.education[0].scale) == ("B.E.", 8.4, "cgpa_10")
    assert [x.title for x in doc.extra_sections] == ["Personal Details", "Declaration"]


def test_volunteer_experience_is_not_work_experience():
    doc = parse("JANE DOE", "jane@example.com", "EXPERIENCE", "Engineer | Acme Corp  2020 – 2022", "• Did work.",
                "VOLUNTEER EXPERIENCE", "Mentor | Code Club  2019 – 2020")
    assert [e.company for e in doc.experience] == ["Acme Corp"]


def test_one_skill_per_bullet_and_pipe_separated_skills():
    doc = parse("JANE DOE", "jane@example.com", "KEY SKILLS", "• Python", "• Apache Kafka", "• SQL",
                "TOOLS & TECHNOLOGIES", "Docker | Kubernetes • Terraform")
    assert [g.items for g in doc.skills] == [["Python", "Apache Kafka", "SQL"], ["Docker", "Kubernetes", "Terraform"]]


def test_contact_sidebar_heading_adds_to_the_header():
    doc = parse("JANE DOE", "SUMMARY", "Backend engineer.", "CONTACT", "jane@example.com", "+91 98000 00000",
                "SKILLS", "Go")
    assert doc.contact.email == "jane@example.com" and doc.contact.phone == "+91 98000 00000"
    assert doc.summary == "Backend engineer."


def test_running_header_on_every_pdf_page_is_read_once():
    pages = ["Jane Doe\njane@example.com\nEXPERIENCE\nEngineer", "Jane Doe\njane@example.com\n• More work.\nPage 2 of 2"]
    assert _drop_running_lines(pages)[1] == "• More work.\nPage 2 of 2"


def _docx(build) -> bytes:  # noqa: ANN001
    d = docx.Document()
    build(d)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_docx_contact_in_page_header_and_two_column_layout_table():
    def build(d):  # noqa: ANN001
        d.sections[0].header.paragraphs[0].text = "Jane Doe | jane@example.com | +91 98000 00000"
        d.sections[0].footer.paragraphs[0].text = "Page 1"
        d.add_paragraph("SUMMARY")
        d.add_paragraph("Backend engineer with Python.")
        table = d.add_table(rows=1, cols=2)
        left, right = table.rows[0].cells
        left.paragraphs[0].text = "SKILLS"
        left.add_paragraph("Python, SQL")
        right.paragraphs[0].text = "EXPERIENCE"
        right.add_paragraph("Software Engineer | Acme Corp  Jan 2020 – Present")
        right.add_paragraph("Built APIs.", style="List Bullet")
        d.add_paragraph("EDUCATION")
        d.add_paragraph("B.Tech, 2019")

    fmt, doc = parse_resume(_docx(build), "cv.docx")
    assert fmt == "docx"
    assert doc.contact.name == "Jane Doe" and doc.contact.email == "jane@example.com"
    assert doc.skills[0].items == ["Python", "SQL"]
    assert doc.experience[0].company == "Acme Corp" and doc.experience[0].bullets[0].text == "Built APIs."
    assert [e.raw for e in doc.education] == ["B.Tech, 2019"]  # the table is read where it sits, not appended at the end
