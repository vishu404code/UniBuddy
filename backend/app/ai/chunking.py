from dataclasses import dataclass

from app.ai.pdf_extractor import HEADING_PREFIX, PageText


@dataclass(frozen=True)
class Chunk:
    chunk_index: int
    page_number: int
    content: str


def _windows(text: str, max_chars: int, overlap: int) -> list[str]:
    step = max_chars - overlap
    if step <= 0:
        # Defense in depth: settings validation refuses this at startup, so the loop below can always advance.
        raise ValueError("chunk overlap must be smaller than the chunk size")
    pieces = []
    start = 0
    while True:
        pieces.append(text[start : start + max_chars])
        if start + max_chars >= len(text):
            break
        start += step
    return pieces


def _page_pieces(text: str, max_chars: int, overlap: int) -> list[str]:
    """Split one page into pieces no longer than max_chars, keeping lines whole when possible."""
    pieces: list[str] = []
    for line in text.split("\n"):
        if len(line) <= max_chars:
            pieces.append(line)
        else:
            pieces.extend(_windows(line, max_chars, overlap))
    return pieces


def _pack(pieces: list[str], max_chars: int, overlap: int, heading: str = "") -> tuple[list[str], str]:
    """Packs lines into chunks. A chunk that starts under a section heading begins with that heading, so the
    passage keeps its context when it is found on its own. Returns the chunks and the heading in force at the end."""
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        is_heading = piece.startswith(HEADING_PREFIX)
        prefix = heading if heading and not is_heading else ""
        if not current:
            current = f"{prefix}\n{piece}" if prefix and len(prefix) + 1 + len(piece) <= max_chars else piece
        elif len(current) + 1 + len(piece) <= max_chars:
            current = f"{current}\n{piece}"
        else:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            current = piece
            for candidate in ("\n".join(p for p in (prefix, tail, piece) if p), "\n".join(p for p in (prefix, piece) if p)):
                if len(candidate) <= max_chars:
                    current = candidate
                    break
        if is_heading:
            heading = piece[: max_chars // 4]
    if current:
        chunks.append(current)
    return chunks, heading


def chunk_pages(pages: list[PageText], max_chars: int, overlap: int) -> list[Chunk]:
    if overlap < 0 or overlap >= max_chars:
        raise ValueError("overlap must be >= 0 and smaller than max_chars")

    chunks: list[Chunk] = []
    heading = ""  # a section can continue onto the next page
    for page in pages:
        pieces = _page_pieces(page.text, max_chars, overlap)
        packed, heading = _pack(pieces, max_chars, overlap, heading)
        for content in packed:
            chunks.append(Chunk(chunk_index=len(chunks), page_number=page.page_number, content=content))
    return chunks
