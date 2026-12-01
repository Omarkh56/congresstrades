"""The House Clerk's yearly financial-disclosure index.

Each year the Clerk publishes a zip (e.g. 2024FD.zip) holding an XML file with
one record per disclosure filed that year: annual reports, Periodic Transaction
Reports (PTRs), extensions, amendments, and so on. This module downloads it,
unzips it, and loads the XML into a DataFrame with one row per filing.

The loader does not assume any field names: every child tag of a record becomes
a column, so we can inspect what the Clerk actually publishes.
"""

from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from src.config import HOUSE_RAW, relative_to_root
from src.fetch import PoliteSession, download_file
from src.logs import log_issue

HOUSE_BASE_URL = "https://disclosures-clerk.house.gov/public_disc"

# Which field marks a PTR. Found by inspecting 2024FD.xml: <FilingType> holds a
# one-letter code with 12 values (C, X, P, O, A, D, W, H, T, B, G, E) and the zip
# has no legend. "P" is the PTR code: its PDFs live under /ptr-pdfs/, and the
# smoke test checks that a sample PDF actually reads "Periodic Transaction Report".
# The meanings of the other 11 codes are not verified yet.
PTR_FIELD = "FilingType"
PTR_CODE = "P"


def index_url(year: int) -> str:
    """URL of the yearly index zip, e.g. .../financial-pdfs/2024FD.zip."""
    return f"{HOUSE_BASE_URL}/financial-pdfs/{year}FD.zip"


def download_index(year: int, session: PoliteSession) -> Path | None:
    """Download the yearly index zip to data/raw/house/ (skipped if already there)."""
    return download_file(index_url(year), HOUSE_RAW / f"{year}FD.zip", session, expected_start=b"PK")


def extract_index(zip_path: Path) -> Path:
    """Unzip into a folder next to the zip (2024FD.zip -> 2024FD/) and return that folder.

    Files that already exist are skipped and logged. Folder paths inside the zip
    are dropped, so nothing can be written outside the target folder.
    """
    out_dir = zip_path.with_suffix("")
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            target = out_dir / Path(member.filename).name
            if target.exists():
                log_issue("downloads", "unzip", member.filename, "skipped",
                          f"already extracted to {relative_to_root(target)}")
                continue
            target.write_bytes(zf.read(member))
    return out_dir


def find_index_xml(folder: Path) -> Path:
    """Return the single .xml file in an extracted index folder."""
    xml_files = sorted(folder.glob("*.xml"))
    if len(xml_files) != 1:
        raise FileNotFoundError(f"Expected one .xml file in {folder}, found {len(xml_files)}")
    return xml_files[0]


def download_indexes(years: Iterable[int], session: PoliteSession) -> dict[int, Path]:
    """Download and unzip each year's index. Returns {year: xml_path} for the years that worked.

    A year that fails to download or unzip is logged and skipped; the rest carry on.
    Cached zips are not downloaded again, so the current (partial) year stays frozen
    at its first download: delete its zip to refresh it.
    """
    xml_paths: dict[int, Path] = {}
    for year in years:
        zip_path = download_index(year, session)
        if zip_path is None:
            continue  # download_file already logged why
        try:
            xml_paths[year] = find_index_xml(extract_index(zip_path))
        except (zipfile.BadZipFile, FileNotFoundError) as exc:
            log_issue("downloads", "unzip", relative_to_root(zip_path), "failed", str(exc))
            print(f"  FAILED:     unzip {relative_to_root(zip_path)} ({exc})")
    return xml_paths


def load_index(xml_path: Path) -> pd.DataFrame:
    """Load the index XML into a DataFrame: one row per record, one column per child tag.

    All values are kept as text (stripped); empty tags become empty strings.
    Parsing dates or numbers happens later, once we know the fields.
    """
    root = ET.parse(xml_path).getroot()
    records = [{child.tag: (child.text or "").strip() for child in record} for record in root]
    return pd.DataFrame(records)


def ptr_filings(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only Periodic Transaction Reports (FilingType == "P")."""
    return df[df[PTR_FIELD] == PTR_CODE].copy()


def full_names(df: pd.DataFrame) -> pd.Series:
    """Readable filer names, "First Last Suffix", skipping empty parts."""
    return df.apply(
        lambda row: " ".join(part for part in (row["First"], row["Last"], row["Suffix"]) if part),
        axis=1,
    )


def low_cardinality_columns(df: pd.DataFrame, max_unique: int = 30) -> dict[str, pd.Series]:
    """Value counts for every column with at most max_unique distinct values.

    These are the "code" columns (types, categories, flags), the place to look
    for the field that marks a filing as a PTR.
    """
    return {
        col: df[col].value_counts(dropna=False)
        for col in df.columns
        if df[col].nunique(dropna=False) <= max_unique
    }
