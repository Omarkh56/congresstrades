"""Summary tables for the project dashboard, written to reports/dashboard/*.csv.

Run from the project root:   python -m src.dashboard_data
Needs data/processed/ptr_index.csv (python -m src.build_ptr_index).

Reads only files already on disk; it makes no downloads. The CSVs are small
aggregates of public filings, so they are safe to commit:
  ptrs_by_year.csv    per index year: PTRs, filers, DocID families, late filings
  ptrs_by_month.csv   PTRs per calendar month of the filing date
  filers.csv          one row per filer: PTR count, first and last filing date
  pdf_checks.csv      every PTR PDF on disk: text layer or scan
  status.csv          what is verified, what isn't, and where the pipeline stands
"""

from __future__ import annotations

import sys
from datetime import datetime

import pandas as pd

from src.build_ptr_index import FILER_KEY
from src.build_ptr_index import OUTPUT_PATH as PTR_INDEX_PATH
from src.config import HOUSE_RAW, PROJECT_ROOT, relative_to_root
from src.fetch import MIN_SECONDS_BETWEEN_REQUESTS
from src.house_index import full_names
from src.ptr_pdf import extract_pdf_text, ptr_pdf_path, says_ptr, text_layer_summary

DASHBOARD_DIR = PROJECT_ROOT / "reports" / "dashboard"
# DocIDs come in three shapes, told apart by their first digit (see CLAUDE.md).
FAMILIES = {"2": "8-digit, starts with 2", "8": "7-digit, starts with 8", "9": "7-digit, starts with 9"}
PDF_CHECK_COLUMNS = ["doc_id", "index_year", "filer", "filing_date", "id_shape", "pages", "text_chars",
                     "images", "largest_image_pct", "verdict", "says_ptr", "size_kb"]


def load_ptr_index() -> pd.DataFrame:
    """ptr_index.csv plus three helper columns: filed (a date), family (DocID's first digit), name."""
    df = pd.read_csv(PTR_INDEX_PATH, dtype=str, keep_default_na=False)
    unknown = set(df["DocID"].str[0]) - set(FAMILIES)
    if unknown:
        raise ValueError(f"DocIDs with an unexpected first digit: {sorted(unknown)}; update FAMILIES")
    return df.assign(
        filed=pd.to_datetime(df["FilingDate"], format="%m/%d/%Y"),
        family=df["DocID"].str[0],
        name=full_names(df),
    )


def by_year(df: pd.DataFrame) -> pd.DataFrame:
    """One row per index year: PTRs, distinct filers, count per DocID family, filed in a later year."""
    year = df["index_year"]
    out = pd.DataFrame({
        "ptrs": df.groupby(year).size(),
        "distinct_filers": df.drop_duplicates(["index_year", *FILER_KEY]).groupby("index_year").size(),
        **{f"docid_{digit}": (df["family"] == digit).groupby(year).sum() for digit in FAMILIES},
        "filed_in_later_year": (df["filed"].dt.year > year.astype(int)).groupby(year).sum(),
    })
    return out.rename_axis("index_year").reset_index()


def by_month(df: pd.DataFrame) -> pd.DataFrame:
    """PTRs per calendar month of the filing date, with empty months shown as 0."""
    counts = df["filed"].dt.to_period("M").value_counts().sort_index()
    months = pd.period_range(counts.index.min(), counts.index.max(), freq="M")
    counts = counts.reindex(months, fill_value=0)
    return pd.DataFrame({"month": months.strftime("%Y-%m"), "ptrs": counts.to_numpy()})


def filers(df: pd.DataFrame) -> pd.DataFrame:
    """One row per filer (last name, first name, district), most PTRs first.

    Approximate: one person whose name is spelled two ways counts as two filers.
    """
    out = (
        df.groupby(FILER_KEY, sort=False)
        .agg(name=("name", "first"), ptrs=("DocID", "size"), first_filed=("filed", "min"),
             last_filed=("filed", "max"), years_with_ptrs=("index_year", "nunique"))
        .reset_index()
        .rename(columns={"StateDst": "state_district"})
    )
    out["filer"] = out["name"] + " (" + out["state_district"] + ")"
    if out["filer"].duplicated().any():
        raise ValueError("Two filers share a display name and district; the filer key is not unique")
    for col in ("first_filed", "last_filed"):
        out[col] = out[col].dt.strftime("%Y-%m-%d")
    columns = ["filer", "name", "state_district", "ptrs", "first_filed", "last_filed", "years_with_ptrs"]
    return out.sort_values(["ptrs", "filer"], ascending=[False, True])[columns].reset_index(drop=True)


def pdf_checks(df: pd.DataFrame) -> pd.DataFrame:
    """Every PTR PDF already on disk: pages, text characters, images, verdict."""
    rows = []
    for row in df.itertuples(index=False):
        path = ptr_pdf_path(int(row.index_year), row.DocID)
        if not path.exists():
            continue
        summary = text_layer_summary(path)
        text, _ = extract_pdf_text(path)
        rows.append({
            "doc_id": row.DocID, "index_year": row.index_year,
            "filer": f"{row.name} ({row.StateDst})", "filing_date": row.filed.strftime("%Y-%m-%d"),
            "id_shape": FAMILIES[row.family], "pages": summary["pages"],
            "text_chars": summary["text_chars"], "images": summary["images"],
            "largest_image_pct": round(100 * summary["largest_image_coverage"]),
            "verdict": summary["label"],
            "says_ptr": says_ptr(text),
            "size_kb": round(path.stat().st_size / 1024),
        })
    return pd.DataFrame(rows, columns=PDF_CHECK_COLUMNS)


def id_shape_finding(df: pd.DataFrame, pdfs: pd.DataFrame, digit: str) -> tuple[str, str, str, str]:
    """Status row for one DocID shape, worked out from the sampled PDFs of that shape."""
    sampled = pdfs[pdfs["id_shape"] == FAMILIES[digit]]
    if sampled.empty:
        return ("Finding", f"IDs starting with {digit}", "Not checked",
                f'{(df["family"] == digit).sum():,} filings; no PDF sampled yet')
    scans = int((sampled["verdict"] == "scanned (no text layer)").sum())
    if scans == len(sampled):
        claim = "are scanned paper filings"
    elif scans == 0:
        claim = "have a text layer"
    else:
        claim = "are a mix of scans and text"
    return ("Finding", f"IDs starting with {digit} {claim}", "Partly verified",
            f"{scans} of {len(sampled)} sampled PDFs have no text layer")


def status(df: pd.DataFrame, pdfs: pd.DataFrame) -> pd.DataFrame:
    """Findings (verified or not) and pipeline progress, with counts computed from the data."""
    total = len(df)
    with_text = pdfs[pdfs["says_ptr"] != "unknown (scan)"]
    late = df[df["filed"].dt.year > df["index_year"].astype(int)]
    late_all_paper = late["family"].isin(["8", "9"]).all()
    zip_2026 = HOUSE_RAW / "2026FD.zip"
    snapshot = datetime.fromtimestamp(zip_2026.stat().st_mtime).strftime("%Y-%m-%d") if zip_2026.exists() else "?"
    remaining = sum(not ptr_pdf_path(int(y), d).exists() for y, d in zip(df["index_year"], df["DocID"]))
    hours = remaining * MIN_SECONDS_BETWEEN_REQUESTS / 3600

    rows = [
        ("Finding", 'FilingType "P" marks a PTR', "Partly verified",
         f'{(with_text["says_ptr"] == "yes").sum()} of {len(with_text)} sample PDF(s) with text say '
         '"Periodic Transaction Report"'),
        id_shape_finding(df, pdfs, "8"),
        id_shape_finding(df, pdfs, "9"),
        ("Finding", "Meaning of the other 11 FilingType codes", "Not checked", "The index zip has no legend"),
        ("Finding", "The index year can differ from the filing year", "Verified",
         f"{len(late):,} filings ({len(late) / total:.1%}) were filed in a later year than their index"
         + ("; all have 7-digit (paper) IDs" if late_all_paper else "")),
        ("Finding", "The 2026 index is a snapshot", "Note",
         f"Downloaded {snapshot} and cached, so later 2026 filings are missing"),
        ("Pipeline", "Setup: project, polite downloader, smoke test", "Done", "commit 0b43900"),
        ("Pipeline", "Part A: PTR list 2015-2026", "Done", "commit 9b2f577"),
        ("Pipeline", "Part B: download every PTR PDF", "Waiting for OK",
         f"{remaining:,} PDFs to download, about {hours:.1f} h at 1 request per second"),
        ("Pipeline", "Part C: parse the PDFs into trades", "Not started", ""),
        ("Pipeline", "Part D: unit tests, pinned versions, README", "Not started", ""),
    ]
    return pd.DataFrame(rows, columns=["area", "item", "status", "evidence"])


def main() -> int:
    """Build all five tables, save them, and print their sizes."""
    df = load_ptr_index()
    pdfs = pdf_checks(df)
    tables = {
        "ptrs_by_year.csv": by_year(df),
        "ptrs_by_month.csv": by_month(df),
        "filers.csv": filers(df),
        "pdf_checks.csv": pdfs,
        "status.csv": status(df, pdfs),
    }
    DASHBOARD_DIR.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        path = DASHBOARD_DIR / name
        table.to_csv(path, index=False)
        print(f"{relative_to_root(path)}: {len(table):,} rows x {table.shape[1]} columns")
    return 0


if __name__ == "__main__":
    sys.exit(main())
