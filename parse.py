"""PDF text extraction with PyMuPDF."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pymupdf


class ParseError(RuntimeError):
    """The PDF is corrupt or password protected."""


@dataclass
class ParsedPDF:
    pages: list[str]

    @property
    def text(self) -> str:
        return "\n\n".join(page for page in self.pages if page)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def needs_ocr(self) -> bool:
        """True when there is no text layer at all, so it is probably a scan."""
        return not self.text


def parse_pdf(source: bytes | str | Path) -> ParsedPDF:
    """Extract text from PDF bytes or a file path."""
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ParseError("PDF is password protected")
            return ParsedPDF([page.get_text(sort=True).strip() for page in doc])
    except ParseError:
        raise
    except Exception as exc:  # PyMuPDF raises several unrelated types
        raise ParseError(f"Could not read PDF: {exc}") from exc
