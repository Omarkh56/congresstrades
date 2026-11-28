"""Smoke test: check that prices, the House index and one PTR PDF work end to end.

Run from the project root:   python -m src.smoke_test

Safe to rerun: downloads are cached in data/raw/ and skipped on the next run.
Skips and failures are logged to data/processed/logs/.
"""

from __future__ import annotations

import sys

import pandas as pd

from src.config import LOG_DIR, relative_to_root
from src.fetch import PoliteSession
from src.house_index import (
    PTR_CODE,
    PTR_FIELD,
    download_index,
    extract_index,
    find_index_xml,
    full_names,
    load_index,
    low_cardinality_columns,
    ptr_filings,
)
from src.logs import log_issue
from src.ptr_pdf import download_ptr_pdf, extract_pdf_text, ptr_pdf_url

YEAR = 2024
N_EXAMPLES = 3
N_TEXT_LINES = 40
LOG_NAME = "smoke_test"


def section(title: str) -> None:
    """Print a visible section header."""
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def check_prices(ticker: str = "SPY", n_days: int = 5) -> bool:
    """(a) Print the last n_days daily closes (unadjusted) from yfinance. Returns True on success."""
    import yfinance as yf

    try:
        history = yf.Ticker(ticker).history(period="1mo", auto_adjust=False)
    except Exception as exc:  # yfinance raises many different error types
        log_issue(LOG_NAME, "prices", ticker, "failed", repr(exc))
        print(f"FAILED: {exc!r}")
        return False
    if history.empty:
        log_issue(LOG_NAME, "prices", ticker, "failed", "yfinance returned no rows")
        print("FAILED: yfinance returned no rows")
        return False
    closes = history["Close"].tail(n_days)
    closes.index = closes.index.date
    print(f"{ticker} last {n_days} daily closes (USD, not adjusted for dividends):")
    print(closes.round(2).to_string())
    return True


def check_house_index(year: int, session: PoliteSession) -> pd.DataFrame | None:
    """(b) Download, unzip and inspect the yearly index. Returns example PTR rows, or None."""
    zip_path = download_index(year, session)
    if zip_path is None:
        return None
    xml_path = find_index_xml(extract_index(zip_path))
    df = load_index(xml_path)

    print(f"\nFile: {relative_to_root(xml_path)}")
    print(f"Fields in each record: {', '.join(df.columns)}")
    print(f"\nCode-like fields (30 or fewer distinct values) and their counts:")
    for column, counts in low_cardinality_columns(df).items():
        values = ", ".join(f"{value or '(empty)'}={count}" for value, count in counts.items())
        print(f"  {column}: {values}")

    ptrs = ptr_filings(df)
    print(f"\nPTR marker: {PTR_FIELD} == {PTR_CODE!r}")
    print(f"Total filings in {year}: {len(df):,}")
    print(f"PTR filings in {year}:   {len(ptrs):,} from {full_names(ptrs).nunique()} distinct filers")

    # One PTR from each of the first three filers, so the examples are different people.
    ptrs = ptrs.assign(Name=full_names(ptrs))
    examples = ptrs.drop_duplicates("Name").head(N_EXAMPLES)[["Name", "StateDst", "FilingDate", "DocID"]]
    print(f"\n{N_EXAMPLES} example PTRs:")
    print(examples.to_string(index=False))
    return examples


def check_ptr_pdf(year: int, doc_id: str, session: PoliteSession) -> bool:
    """(c) Download one PTR PDF and print the start of its text. Returns True if text was found."""
    print(f"URL: {ptr_pdf_url(year, doc_id)}")
    pdf_path = download_ptr_pdf(year, doc_id, session)
    if pdf_path is None:
        return False

    text, n_pages = extract_pdf_text(pdf_path)
    lines = [line for line in text.splitlines() if line.strip()]
    print(f"\nFirst {N_TEXT_LINES} non-empty lines of text:\n" + "-" * 72)
    print("\n".join(lines[:N_TEXT_LINES]))
    print("-" * 72)

    says_ptr = "periodic transaction report" in text.lower()
    print(f"Pages: {n_pages} | characters of text: {len(text):,} | non-empty lines: {len(lines)}")
    print(f'Contains "Periodic Transaction Report": {says_ptr}')
    if not text.strip():
        log_issue(LOG_NAME, "pdf_text", relative_to_root(pdf_path), "failed",
                  "no text layer found (probably a scan; would need OCR)")
        return False
    if not says_ptr:
        log_issue(LOG_NAME, "pdf_text", relative_to_root(pdf_path), "failed",
                  'text does not contain "Periodic Transaction Report"; check the PTR code')
    return says_ptr


def main() -> int:
    """Run the three checks and return 0 if all passed, 1 otherwise."""
    section("(a) Prices: yfinance")
    prices_ok = check_prices()

    section(f"(b) House Clerk {YEAR} disclosure index")
    session = PoliteSession()
    examples = check_house_index(YEAR, session)

    section("(c) One PTR PDF: text extraction with pdfplumber")
    pdf_ok = False
    if examples is not None:
        pdf_ok = check_ptr_pdf(YEAR, examples.iloc[0]["DocID"], session)

    section("Summary")
    results = {"prices": prices_ok, "house index": examples is not None, "PTR PDF text": pdf_ok}
    for name, ok in results.items():
        print(f"  {name:<14} {'OK' if ok else 'FAILED'}")
    print(f"  logs: {relative_to_root(LOG_DIR)}/")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
