import pymupdf
import pytest

from app.ai.chunking import chunk_pages
from app.ai.pdf_extractor import PageText, PdfHasNoTextError, PdfProcessingError, extract_pages


def _pdf(*page_texts: str | None) -> bytes:
    document = pymupdf.open()
    for text in page_texts:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def test_extracts_text_per_page_and_keeps_original_page_numbers():
    data = _pdf("Fee policy: pay by the second week.", None, "Attendance: 75 percent is required.")

    extracted = extract_pages(data)

    assert extracted.page_count == 3
    assert [(p.page_number, p.text) for p in extracted.pages] == [
        (1, "Fee policy: pay by the second week."),
        (3, "Attendance: 75 percent is required."),
    ]


def test_rejects_bytes_that_are_not_a_pdf():
    with pytest.raises(PdfProcessingError, match="not a PDF"):
        extract_pages(b"hello world")


def test_rejects_corrupted_pdf():
    with pytest.raises(PdfProcessingError, match="corrupted"):
        extract_pages(b"%PDF-1.4\nthis is not a real pdf body")


def test_pdf_without_text_layer_is_reported_as_scanned():
    with pytest.raises(PdfHasNoTextError, match="OCR"):
        extract_pages(_pdf(None))


def test_chunks_keep_page_numbers_and_respect_max_length():
    long_line = " ".join(f"word{i}" for i in range(400))
    pages = [PageText(page_number=2, text=long_line), PageText(page_number=5, text="Short note.")]

    chunks = chunk_pages(pages, max_chars=200, overlap=40)

    assert all(len(c.content) <= 200 for c in chunks)
    assert {c.page_number for c in chunks} == {2, 5}
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert chunks[-1].page_number == 5
    assert chunks[-1].content == "Short note."


def test_chunks_overlap_when_a_long_line_is_split():
    text = "".join(str(i % 10) for i in range(500))
    chunks = chunk_pages([PageText(page_number=1, text=text)], max_chars=100, overlap=20)

    assert len(chunks) > 1
    assert chunks[0].content[-20:] == chunks[1].content[:20]


def test_overlap_must_be_smaller_than_chunk_size():
    with pytest.raises(ValueError):
        chunk_pages([PageText(page_number=1, text="x")], max_chars=50, overlap=50)


def _structured_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Examination Schedule", fontsize=20)
    page.insert_text((72, 90), "All exams start at 10 am in the main block.", fontsize=11)
    # A 3 x 2 ruled table: header row plus two courses.
    rows = [("Course", "Exam date"), ("CS-301", "12 Dec"), ("MA-201", "15 Dec")]
    x0, y0, w, h = 72, 110, 160, 22
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            rect = pymupdf.Rect(x0 + c * w, y0 + r * h, x0 + (c + 1) * w, y0 + (r + 1) * h)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 4, rect.y1 - 6), value, fontsize=11)
    page.insert_text((72, 200), "Late arrivals are not allowed after 30 minutes.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def test_tables_are_read_row_by_row_with_column_names_and_headings_are_marked():
    text = extract_pages(_structured_pdf()).pages[0].text
    lines = text.split("\n")
    assert lines[0] == "## Examination Schedule"
    assert "Course: CS-301 | Exam date: 12 Dec" in lines
    assert "Course: MA-201 | Exam date: 15 Dec" in lines
    # Reading order is kept: the table sits between the two paragraphs.
    assert lines.index("Course: CS-301 | Exam date: 12 Dec") < lines.index("Late arrivals are not allowed after 30 minutes.")


def test_chunks_after_a_heading_start_with_it_and_stay_within_the_limit():
    pages = [PageText(1, "## Hostel Rules\n" + "\n".join(f"Rule {i}: quiet hours apply after ten." for i in range(12))),
             PageText(2, "Visitors must sign in at the gate.")]
    chunks = chunk_pages(pages, max_chars=200, overlap=0)
    assert len(chunks) > 2
    assert all(c.content.startswith("## Hostel Rules") for c in chunks)  # the section carries onto page 2
    assert all(len(c.content) <= 200 for c in chunks)


def test_table_reading_does_not_load_the_machine_learning_layout_model():
    """PyMuPDF's layout model (onnxruntime + numpy) took a 7-page PDF to about 430 MB and crashed the 512 MB
    Render instance on 4 Dec 2026. Run in a fresh interpreter so other tests' imports do not hide it."""
    import subprocess
    import sys

    code = (
        "import sys, tests.test_pdf_and_chunking as t; from app.ai.pdf_extractor import extract_pages; "
        "text = '\\n'.join(p.text for p in extract_pages(t._structured_pdf()).pages); "
        "assert 'onnxruntime' not in sys.modules, 'layout model loaded'; print(text)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-500:]
    assert "CS-301" in result.stdout and "Exam date" in result.stdout  # the table is still read
