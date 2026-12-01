"""Build data/processed/ptr_index.csv: every House PTR in the 2015-2026 yearly indexes.

Run from the project root:   python -m src.build_ptr_index

Downloads any missing yearly index (cached, 1 request/second), keeps the rows
with FilingType == "P", and adds two columns:
  index_year  which yearly zip the row came from (the index has its own Year field too)
  pdf_url     where that filing's PDF lives
All values are saved as text. Read it back with pd.read_csv(path, dtype=str).

Also prints sanity checks and a per-year summary, and saves that summary to
data/processed/ptr_index_by_year.csv.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from src.config import DATA_PROCESSED, relative_to_root
from src.fetch import PoliteSession
from src.house_index import download_indexes, load_index, ptr_filings
from src.logs import log_issue
from src.ptr_pdf import is_safe_doc_id, ptr_pdf_url

FIRST_YEAR = 2015
LAST_YEAR = 2026
OUTPUT_PATH = DATA_PROCESSED / "ptr_index.csv"
SUMMARY_PATH = DATA_PROCESSED / "ptr_index_by_year.csv"
# A "distinct filer" is a unique (last name, first name, district). Approximate:
# the same person's name is sometimes written differently across filings.
FILER_KEY = ["Last", "First", "StateDst"]


def build_ptr_index(xml_paths: dict[int, Path]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Stack every year's PTR rows, original fields untouched, plus index_year and pdf_url.

    Returns (ptr_index, year_info). year_info has one row per year with the total
    number of filings (all types) and the list of fields that year's XML uses.
    """
    frames: list[pd.DataFrame] = []
    info_rows: list[dict[str, object]] = []
    for year, xml_path in sorted(xml_paths.items()):
        index = load_index(xml_path)
        info_rows.append({"index_year": str(year), "all_filings": len(index),
                          "fields": ", ".join(index.columns)})
        ptrs = ptr_filings(index)
        ptrs["index_year"] = str(year)
        frames.append(ptrs)

    df = pd.concat(frames, ignore_index=True).fillna("")
    df["pdf_url"] = [
        ptr_pdf_url(int(year), doc_id) if is_safe_doc_id(doc_id) else ""
        for year, doc_id in zip(df["index_year"], df["DocID"])
    ]
    return df, pd.DataFrame(info_rows)


def run_checks(df: pd.DataFrame, year_info: pd.DataFrame) -> dict[str, int]:
    """Print and return counts of anything unexpected. All zeros means nothing odd was found."""
    usual_fields = year_info["fields"].mode()[0]
    odd_field_years = year_info.loc[year_info["fields"] != usual_fields, "index_year"].tolist()
    year_mismatch = df[df["Year"] != df["index_year"]]
    duplicates = df[df["DocID"].duplicated(keep=False)]
    unsafe = df[df["pdf_url"] == ""]

    for row in unsafe.itertuples():
        log_issue("ptr_index", "pdf_url", f"{row.index_year}/{row.DocID}", "skipped",
                  "DocID has characters other than letters and digits; no URL built")

    print(f"\nFields used by most years: {usual_fields}")
    print(f"Years with a different field list: {odd_field_years or 'none'}")
    for year in odd_field_years:
        print(f"  {year}: {year_info.set_index('index_year').loc[year, 'fields']}")
    print(f"Rows whose Year field differs from the zip's year: {len(year_mismatch):,}")
    if len(year_mismatch):
        print(year_mismatch.groupby(["index_year", "Year"]).size().rename("rows").to_string())
    print(f"Rows with a DocID that appears more than once: {len(duplicates):,}")
    if len(duplicates):
        print(duplicates.sort_values("DocID").head(10).to_string(index=False))
    print(f"Rows with an unsafe DocID (no URL built): {len(unsafe):,}")

    return {"odd_field_years": len(odd_field_years), "year_mismatch": len(year_mismatch),
            "duplicate_doc_id_rows": len(duplicates), "unsafe_doc_ids": len(unsafe)}


def summarize_by_year(df: pd.DataFrame, year_info: pd.DataFrame) -> pd.DataFrame:
    """Per year: all filings, PTRs, distinct filers, DocIDs starting with 8 (count and share)."""
    years = year_info.set_index("index_year")
    summary = pd.DataFrame(index=years.index)
    summary["all_filings"] = years["all_filings"]
    summary["ptrs"] = df.groupby("index_year").size()
    summary["distinct_filers"] = df.drop_duplicates(["index_year", *FILER_KEY]).groupby("index_year").size()
    summary["docid_starts_8"] = df["DocID"].str.startswith("8").groupby(df["index_year"]).sum()
    summary = summary.fillna(0).astype(int)

    total = summary.sum()
    total["distinct_filers"] = len(df.drop_duplicates(FILER_KEY))  # across all years, not a sum
    summary.loc["all years"] = total
    summary["share_8"] = (summary["docid_starts_8"] / summary["ptrs"].where(summary["ptrs"] > 0)).round(3)
    return summary


def main() -> int:
    """Download the indexes, build and save ptr_index.csv, print checks and the summary."""
    years = range(FIRST_YEAR, LAST_YEAR + 1)
    print(f"Yearly indexes {FIRST_YEAR}-{LAST_YEAR}:")
    xml_paths = download_indexes(years, PoliteSession())
    missing = sorted(set(years) - set(xml_paths))
    print(f"Years available: {len(xml_paths)} of {len(years)}"
          + (f" (missing: {missing}, see data/processed/logs/downloads.csv)" if missing else ""))
    if not xml_paths:
        return 1

    df, year_info = build_ptr_index(xml_paths)
    checks = run_checks(df, year_info)

    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUTPUT_PATH, index=False)
    summary = summarize_by_year(df, year_info)
    summary.to_csv(SUMMARY_PATH, index_label="index_year")

    print(f"\nSaved {len(df):,} PTR rows x {df.shape[1]} columns to {relative_to_root(OUTPUT_PATH)}")
    print(f"Columns: {', '.join(df.columns)}")
    print(f"\nPer year (also saved to {relative_to_root(SUMMARY_PATH)}):")
    print(summary.to_string())
    return 0 if not missing and not any(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
