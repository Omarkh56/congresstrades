"""Download individual House PTR PDFs and extract their text.

Each PTR in the yearly index has a document ID; its PDF lives at
https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/<YEAR>/<DocID>.pdf
and is cached at data/raw/house/ptr-pdfs/<YEAR>/<DocID>.pdf.
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from src.config import HOUSE_RAW
from src.fetch import PoliteSession, download_file
from src.house_index import HOUSE_BASE_URL

_SAFE_DOC_ID = re.compile(r"^[A-Za-z0-9]+$")


def _check_doc_id(doc_id: str) -> str:
    """Reject IDs with slashes, dots, etc., so an odd value can't build a bad URL or path."""
    if not _SAFE_DOC_ID.match(doc_id):
        raise ValueError(f"Unexpected document ID: {doc_id!r}")
    return doc_id


def ptr_pdf_url(year: int, doc_id: str) -> str:
    """URL of one PTR PDF."""
    return f"{HOUSE_BASE_URL}/ptr-pdfs/{year}/{_check_doc_id(doc_id)}.pdf"


def ptr_pdf_path(year: int, doc_id: str) -> Path:
    """Where that PDF is cached locally."""
    return HOUSE_RAW / "ptr-pdfs" / str(year) / f"{_check_doc_id(doc_id)}.pdf"


def download_ptr_pdf(year: int, doc_id: str, session: PoliteSession) -> Path | None:
    """Download one PTR PDF (skipped if cached). Returns the path, or None on failure."""
    return download_file(ptr_pdf_url(year, doc_id), ptr_pdf_path(year, doc_id), session,
                         expected_start=b"%PDF")


def extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """Return (all text in the PDF, number of pages).

    Pages with no text layer (e.g. a scanned paper filing) contribute nothing,
    so an empty or near-empty result means the PDF would need OCR.
    """
    with pdfplumber.open(pdf_path) as pdf:
        pages = [page.extract_text() or "" for page in pdf.pages]
    return "\n".join(pages), len(pages)
