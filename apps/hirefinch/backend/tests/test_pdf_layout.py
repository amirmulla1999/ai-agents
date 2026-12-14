"""PDF resumes in two columns are read one column at a time, single columns are read as before, and scanned
PDFs are read with OCR only when it is switched on. Every PDF here is generated; no real person's data."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from hirefinch.resume.parser import ResumeParseError, ocr_available, parse_resume, split_columns

W, H = A4


def _pdf(draw) -> bytes:  # noqa: ANN001
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    draw(c)
    c.showPage()
    c.save()
    return buf.getvalue()


def two_column() -> bytes:
    def draw(c):  # noqa: ANN001
        c.setFont("Helvetica-Bold", 18)
        c.drawString(40, H - 50, "Priya Nair")
        c.setFont("Helvetica", 10)
        c.drawString(40, H - 66, "priya.nair@example.com | +91 98000 11111 | Bengaluru, India")
        left = ["SKILLS", "Python", "Kafka", "PostgreSQL", "", "EDUCATION", "B.Tech Computer Science",
                "IIT Madras, 2014 - 2018", "", "LANGUAGES", "English, Hindi"]
        right = ["EXPERIENCE", "Senior Software Engineer | Flipkart", "Jan 2021 - Present",
                 "• Built order APIs in Python serving 2M users", "• Moved events to Kafka, cutting lag by 40%",
                 "Software Engineer | Infosys", "Jul 2018 - Dec 2020", "• Wrote PostgreSQL reports for 12 banks"]
        y = H - 100
        for i in range(max(len(left), len(right))):
            if i < len(left) and left[i]:
                c.drawString(40, y, left[i])
            if i < len(right) and right[i]:
                c.drawString(220, y, right[i])
            y -= 16
    return _pdf(draw)


def one_column_with_dates() -> bytes:
    def draw(c):  # noqa: ANN001
        c.setFont("Helvetica", 10)
        rows = [("Rahul Verma", None), ("rahul.verma@example.com | +91 98000 22222", None), ("EXPERIENCE", None),
                ("Backend Engineer | Acme Corp", "Jan 2020 - Present"), ("• Built billing APIs in Go", None),
                ("Developer | Beta Ltd", "Mar 2018 - Dec 2019"), ("• Wrote ETL jobs in Python", None),
                ("Intern | Gamma Inc", "Jun 2017 - Feb 2018"), ("• Tested mobile apps", None),
                ("SKILLS", None), ("Go, Python, SQL", None)]
        y = H - 50
        for text, date in rows:
            c.drawString(40, y, text)
            if date:
                c.drawRightString(W - 40, y, date)
            y -= 16
    return _pdf(draw)


def test_two_columns_are_read_one_at_a_time():
    _, doc = parse_resume(two_column(), "cv.pdf")
    assert doc.contact.name == "Priya Nair" and doc.contact.email == "priya.nair@example.com"
    assert [e.title for e in doc.experience] == ["Senior Software Engineer", "Software Engineer"]
    assert [b.text for b in doc.experience[0].bullets] == ["Built order APIs in Python serving 2M users",
                                                           "Moved events to Kafka, cutting lag by 40%"]
    assert doc.experience[0].start is not None and doc.experience[1].end is not None
    skills = [s for g in doc.skills for s in g.items]
    assert {"Python", "Kafka", "PostgreSQL"} <= set(skills)
    assert not any("Flipkart" in s or "Engineer" in s for s in skills)  # no job lines mixed into skills
    assert any("IIT Madras" in str(e) for e in doc.education)


def test_one_column_with_right_aligned_dates_is_not_split():
    _, doc = parse_resume(one_column_with_dates(), "cv.pdf")
    assert [e.title for e in doc.experience] == ["Backend Engineer", "Developer", "Intern"]
    assert all(e.start is not None for e in doc.experience)  # each title kept its dates


def test_split_columns_needs_a_heading_on_the_right():
    dates_only = "\n".join(f"Engineer at Company {i}                         Jan 20{10 + i} - Dec 20{11 + i}" for i in range(5))
    assert split_columns(dates_only) is None
    columns = "\n".join(["SKILLS                    EXPERIENCE", "Python                    Engineer | Acme",
                         "Kafka                     Jan 2020 - Present", "SQL                       • Built APIs"])
    assert split_columns(columns) == "SKILLS\nPython\nKafka\nSQL\nEXPERIENCE\nEngineer | Acme\nJan 2020 - Present\n• Built APIs"


def test_a_full_width_line_between_column_bands_stays_in_place():
    layout = "\n".join(["SKILLS                    EXPERIENCE", "Python                    Engineer | Acme",
                        "Kafka                     Jan 2020 - Present",
                        "PROJECTS: a long full-width line that runs right across the page gutter",
                        "Go                        EDUCATION", "Rust                      B.Tech, 2019"])
    assert split_columns(layout).split("\n") == [
        "SKILLS", "Python", "Kafka", "EXPERIENCE", "Engineer | Acme", "Jan 2020 - Present",
        "PROJECTS: a long full-width line that runs right across the page gutter",
        "Go", "Rust", "EDUCATION", "B.Tech, 2019"]


FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


def scanned() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (1240, 1754), 255)  # A4 at 150 dpi
    pen = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), 30) if FONT.exists() else ImageFont.load_default(30)
    lines = ["Anita Desai", "anita.desai@example.com", "", "EXPERIENCE", "Data Analyst | Northwind Traders",
             "Jan 2020 - Present", "Built sales dashboards in SQL", "", "SKILLS", "SQL, Excel, Tableau"]
    for i, text in enumerate(lines):
        pen.text((90, 90 + i * 48), text, fill=0, font=font)
    png = io.BytesIO()
    image.save(png, format="PNG")
    return _pdf(lambda c: c.drawImage(ImageReader(io.BytesIO(png.getvalue())), 0, 0, W, H))


def test_a_scan_without_ocr_says_what_to_upload_instead():
    with pytest.raises(ResumeParseError, match="scanned"):
        parse_resume(scanned(), "scan.pdf")


@pytest.mark.skipif(not ocr_available() or not FONT.exists(), reason="tesseract and pdftoppm are not installed")
def test_a_scan_is_read_with_ocr_when_switched_on():
    _, doc = parse_resume(scanned(), "scan.pdf", ocr=True)
    assert doc.contact.email == "anita.desai@example.com"
    assert [e.title for e in doc.experience] == ["Data Analyst"] and doc.experience[0].start is not None
    assert doc.warnings[0].startswith("read from a scanned PDF")


def test_glued_plain_lines_are_split_by_their_place_on_the_page():
    from hirefinch.resume.parser import _unglued

    layout = "          Riya Sharma\n  riya@example.com | +91 90000 00000\n\nSUMMARY\nEngineer, Acme        2021 – Present"
    # pypdf 7 reads a large name and the line under it as one line.
    assert _unglued("Riya Sharmariya@example.com | +91 90000 00000\nSUMMARY\nEngineer, Acme 2021 – Present", layout) == \
        "Riya Sharma\nriya@example.com | +91 90000 00000\nSUMMARY\nEngineer, Acme 2021 – Present"
    # As many lines or more: plain reading is kept, so resumes that read well today read exactly the same.
    kept = "Riya Sharma\nriya@example.com | +91 90000 00000\nSUMMARY\nEngineer, Acme\n2021 – Present"
    assert _unglued(kept, layout) == kept
    # Different text or order (layout reading went wrong): never trusted.
    assert _unglued("Riya Sharma riya@example.com", "riya@example.com\nRiya Sharma") == "Riya Sharma riya@example.com"


def test_a_comma_splits_title_from_employer_only_when_the_rest_is_an_employer():
    from hirefinch.resume.parser import _split_title_company

    # pypdf 7 reads "Title, Employer (what it does)" and the dates as one line.
    assert _split_title_company("Programme Manager, Asha Trust (nonprofit, 40 staff)") == \
        ["Programme Manager", "Asha Trust (nonprofit, 40 staff)"]
    assert _split_title_company("Software Engineer, Initech Technologies") == ["Software Engineer", "Initech Technologies"]
    # A specialism, or a second title, after the comma is still the title.
    assert _split_title_company("Software Engineer, Backend") == ["Software Engineer, Backend"]
    assert _split_title_company("Senior Developer, Team Lead (Payments)") == ["Senior Developer, Team Lead (Payments)"]
