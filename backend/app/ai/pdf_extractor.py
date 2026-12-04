import logging
from dataclasses import dataclass
from statistics import median

import pymupdf

logger = logging.getLogger(__name__)
HEADING_PREFIX = "## "
MAX_TABLES_PER_PAGE = 8

MAX_PAGES = 300


class PdfProcessingError(Exception):
    """The file is not a PDF we can process."""


class PdfHasNoTextError(PdfProcessingError):
    """The PDF has no text layer, so it is probably scanned and would need OCR."""


@dataclass(frozen=True)
class PageText:
    page_number: int
    text: str


@dataclass(frozen=True)
class ExtractedText:
    page_count: int
    pages: list[PageText]


def _normalize(raw: str) -> str:
    lines = (line.strip() for line in raw.replace("\x00", "").splitlines())
    return "\n".join(line for line in lines if line)


def _clean(text: str | None) -> str:
    return " ".join(str(text or "").replace("\x00", "").split())


def _cell_rows(page, table) -> list[list[str]]:
    """Cell text read from each cell's own box. table.extract() can reorder characters inside a cell
    (CS-301 came out as "CS 301 -"), which would break course codes and dates."""
    rows = []
    for row in getattr(table, "rows", None) or []:
        rows.append([_clean(page.get_text("text", clip=pymupdf.Rect(cell))) if cell else "" for cell in row.cells])
    return rows or [[_clean(cell) for cell in row] for row in (table.extract() or [])]


def _table_lines(page, table) -> list[str]:
    """One line per table row, each value labelled with its column name, so a row found on its own still says
    what each value means ("Course: CS-301 | Exam date: 12 Dec")."""
    rows = _cell_rows(page, table)
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    detected = getattr(table, "header", None)
    header = [_clean(name) for name in (getattr(detected, "names", None) or [])]
    if not any(header):
        header, rows = rows[0], rows[1:]  # no header found: the first row names the columns
    elif not getattr(detected, "external", False) and rows:
        header, rows = rows[0], rows[1:]  # the header is the first row; take its text from the cells too
    lines = ["Table: " + " | ".join(h for h in header if h)] if any(header) else []
    for row in rows:
        cells = [f"{header[i]}: {value}" if i < len(header) and header[i] else value
                 for i, value in enumerate(row) if value]
        if cells:
            lines.append(" | ".join(cells))
    return lines


def _structured_page_text(page) -> str:
    """Page text in reading order with headings marked and tables written row by row."""
    try:
        # The table finder looks for ruled lines; a page without any drawn lines has no table it can find,
        # and skipping it keeps plain text pages fast (about 60 ms a page otherwise).
        has_lines = bool(page.get_cdrawings())
        # use_layout=False keeps the ruled-line table finder and skips PyMuPDF's machine-learning layout model.
        # That model loads onnxruntime and numpy and took an 85 KB, 7-page PDF from about 50 MB to about 430 MB,
        # which crashed the 512 MB Render instance twice on 4 Dec 2026. The tables found were the same.
        tables = list(page.find_tables(use_layout=False).tables)[:MAX_TABLES_PER_PAGE] if has_lines else []
    except Exception:  # table detection is best effort; the text itself is still read below
        tables = []
    table_rects = [pymupdf.Rect(t.bbox) for t in tables]

    lines: list[tuple[float, float, str, bool]] = []  # (y, size, text, bold)
    for block in page.get_text("dict", sort=True).get("blocks", []):
        if block.get("type") != 0:
            continue
        rect = pymupdf.Rect(block["bbox"])
        if any(rect.intersects(t) and (rect & t).get_area() >= 0.5 * max(rect.get_area(), 1) for t in table_rects):
            continue  # written from the table instead, with its column names
        for line in block.get("lines", []):
            spans = [s for s in line.get("spans", []) if _clean(s.get("text"))]
            if not spans:
                continue
            text = _clean(" ".join(s["text"] for s in spans))
            size = max(s.get("size", 0) for s in spans)
            bold = all((s.get("flags", 0) & 16) or "bold" in str(s.get("font", "")).lower() for s in spans)
            lines.append((line["bbox"][1], size, text, bold))

    sizes = [size for _, size, text, _ in lines for _ in range(min(len(text), 200))]
    body = median(sizes) if sizes else 0
    items: list[tuple[float, str]] = []
    for y, size, text, bold in lines:
        short = len(text) <= 120 and not text.endswith((".", ",", ";", ":"))
        is_heading = short and len(text) >= 3 and (size >= body * 1.2 or (bold and size >= body * 0.95 and len(text) <= 80))
        items.append((y, HEADING_PREFIX + text if is_heading else text))
    for table, rect in zip(tables, table_rects):
        try:
            for offset, line in enumerate(_table_lines(page, table)):
                items.append((rect.y0 + offset * 0.001, line))
        except Exception:
            logger.warning("a table could not be read on page %s", page.number + 1)
    items.sort(key=lambda item: item[0])
    return "\n".join(text for _, text in items)


def _page_text(page) -> str:
    try:
        text = _structured_page_text(page)
    except Exception:
        logger.warning("structured reading failed on page %s; using plain text", page.number + 1)
        text = ""
    return text or _normalize(page.get_text())


def extract_pages(data: bytes) -> ExtractedText:
    if not data.startswith(b"%PDF-"):
        raise PdfProcessingError("File is not a PDF")

    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfProcessingError("PDF could not be opened (it may be corrupted)") from exc

    try:
        if document.is_encrypted:
            raise PdfProcessingError("Encrypted PDFs are not supported")
        page_count = document.page_count
        if page_count == 0:
            raise PdfProcessingError("PDF has no pages")
        if page_count > MAX_PAGES:
            raise PdfProcessingError(f"PDF has more than {MAX_PAGES} pages")

        pages: list[PageText] = []
        for index in range(page_count):
            text = _normalize(_page_text(document[index]))
            if text:
                pages.append(PageText(page_number=index + 1, text=text))
    finally:
        document.close()

    if not pages:
        raise PdfHasNoTextError("PDF has no text layer. Scanned PDFs need OCR, which is not enabled yet.")
    return ExtractedText(page_count=page_count, pages=pages)
