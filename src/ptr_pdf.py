"""Download individual House PTR PDFs and extract their text.

Each PTR in the yearly index has a document ID; its PDF lives at
https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/<YEAR>/<DocID>.pdf
and is cached at data/raw/house/ptr/<YEAR>/<DocID>.pdf.
"""

from __future__ import annotations

import re
from pathlib import Path

import pdfplumber

from src.config import HOUSE_RAW, relative_to_root
from src.fetch import PoliteSession, download_file
from src.house_index import HOUSE_BASE_URL
from src.logs import log_issue

_SAFE_DOC_ID = re.compile(r"^[A-Za-z0-9]+$")


def is_safe_doc_id(doc_id: str) -> bool:
    """True if the ID is only letters and digits (safe to put in a URL or file name)."""
    return bool(_SAFE_DOC_ID.match(doc_id))


def _check_doc_id(doc_id: str) -> str:
    """Reject IDs with slashes, dots, etc., so an odd value can't build a bad URL or path."""
    if not is_safe_doc_id(doc_id):
        raise ValueError(f"Unexpected document ID: {doc_id!r}")
    return doc_id


def ptr_pdf_url(year: int, doc_id: str) -> str:
    """URL of one PTR PDF."""
    return f"{HOUSE_BASE_URL}/ptr-pdfs/{year}/{_check_doc_id(doc_id)}.pdf"


def ptr_pdf_path(year: int, doc_id: str) -> Path:
    """Where that PDF is cached locally."""
    return HOUSE_RAW / "ptr" / str(year) / f"{_check_doc_id(doc_id)}.pdf"


def download_ptr_pdf(year: int, doc_id: str, session: PoliteSession, quiet: bool = False) -> Path | None:
    """Download one PTR PDF (skipped if cached). Returns the path, or None on failure."""
    return download_file(ptr_pdf_url(year, doc_id), ptr_pdf_path(year, doc_id), session,
                         expected_start=b"%PDF", quiet=quiet)


def extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """Return (all text in the PDF, number of pages).

    Pages with no text layer (e.g. a scanned paper filing) contribute nothing,
    so an empty or near-empty result means the PDF would need OCR.
    """
    with pdfplumber.open(pdf_path) as pdf:
        pages = [page.extract_text() or "" for page in pdf.pages]
    return "\n".join(pages), len(pages)


def says_ptr(pdf_text: str) -> str:
    """Does the PDF's text mention "Periodic Transaction Report"?

    Returns "yes" or "no", or "unknown (scan)" when there is no text to search:
    a scanned page has no text, which says nothing about what form it is.
    """
    if not pdf_text.strip():
        return "unknown (scan)"
    return "yes" if "periodic transaction report" in pdf_text.lower() else "no"


def render_page(pdf_path: Path, out_path: Path, page_number: int = 1, resolution: int = 100) -> Path:
    """Save one page of a PDF as a PNG image (page_number starts at 1) and return its path.

    Skipped, and logged, if the image already exists, so reruns are cheap.
    """
    if out_path.exists():
        log_issue("pdf_renders", "render", relative_to_root(out_path), "skipped", "already rendered")
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with pdfplumber.open(pdf_path) as pdf:
        pdf.pages[page_number - 1].to_image(resolution=resolution).save(out_path)
    return out_path


def text_layer_summary(pdf_path: Path) -> dict[str, object]:
    """Describe whether a PDF has real text or is a scanned image.

    Counts pages, text characters and embedded images, and measures how much of
    its page the largest image covers. A scan is one big image per page. A small
    logo doesn't count. Labels:
      "text layer"                  text, no page-sized image
      "scanned (no text layer)"     page-sized image, no text: needs OCR
      "scan with text layer"        both: likely a scan someone already OCR'd
      "empty"                       neither
    """
    with pdfplumber.open(pdf_path) as pdf:
        n_pages = len(pdf.pages)
        n_chars = sum(len(page.chars) for page in pdf.pages)
        n_images = sum(len(page.images) for page in pdf.pages)
        coverage = 0.0
        for page in pdf.pages:
            page_area = float(page.width * page.height)
            for image in page.images:
                area = float((image["x1"] - image["x0"]) * (image["bottom"] - image["top"]))
                coverage = max(coverage, area / page_area)
    page_sized_image = coverage >= 0.5
    if n_chars and not page_sized_image:
        label = "text layer"
    elif page_sized_image and not n_chars:
        label = "scanned (no text layer)"
    elif page_sized_image and n_chars:
        label = "scan with text layer"
    else:
        label = "empty"
    return {"pages": n_pages, "text_chars": n_chars, "images": n_images,
            "largest_image_coverage": round(coverage, 2), "label": label}
