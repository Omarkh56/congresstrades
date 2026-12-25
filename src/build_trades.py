"""Parse every House PTR PDF on disk into one table of trades.

Run from the project root:   python -m src.build_trades
Needs data/processed/ptr_index.csv and the PDFs (python -m src.download_ptrs).
Makes no downloads. Safe to rerun: it rebuilds the same files from scratch.

Writes to data/processed/:
  trades_raw.csv           one row per trade, every asset type, amended rows kept
  filings_parsed.csv       one row per PTR, including the ones with no trades to read
  coverage_by_year.csv     PTRs, parsed, scanned and trades per index year
  coverage_by_filer.csv    the same per filer, most scanned PTRs first
  logs/parse_ptrs.csv      every PTR skipped or failed, and every trade with an odd value

A PTR's status is one of:
  parsed      at least one trade was read
  no_text     a scan: the PDF has no text, so it would need OCR
  no_trades   the PDF has text but no trades were found in it
  failed      the parser raised an error (the reason is in the table)
"""

from __future__ import annotations

import os
import sys
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from src import config
from src.build_ptr_index import FILER_KEY
from src.build_ptr_index import OUTPUT_PATH as PTR_INDEX_PATH
from src.config import DATA_PROCESSED, relative_to_root
from src.house_index import full_names
from src.logs import LOG_COLUMNS, log_issue
from src.parse_ptr import TRADE_FIELDS, ParsedPtr, parse_ptr, trade_problems
from src.ptr_pdf import ptr_pdf_path

TRADES_PATH = DATA_PROCESSED / "trades_raw.csv"
FILINGS_PATH = DATA_PROCESSED / "filings_parsed.csv"
COVERAGE_YEAR_PATH = DATA_PROCESSED / "coverage_by_year.csv"
COVERAGE_FILER_PATH = DATA_PROCESSED / "coverage_by_filer.csv"
LOG_NAME = "parse_ptrs"
STATUSES = ["parsed", "no_text", "no_trades", "failed"]
FILING_COLUMNS = ["doc_id", "index_year", "filer", "state_district", "filing_date"]


def parse_one(key: tuple[int, str]) -> tuple[ParsedPtr | None, str]:
    """Parse one PTR given (index year, DocID). Returns (result, error message); one of them is empty."""
    try:
        return parse_ptr(ptr_pdf_path(*key)), ""
    except Exception as error:  # one bad PDF must not stop the other 7,752
        return None, f"{type(error).__name__}: {error}"


def parse_all(keys: list[tuple[int, str]]) -> list[tuple[ParsedPtr | None, str]]:
    """Parse many PTRs at once, one worker per processor core. Results keep the order of keys."""
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as pool:
        return list(pool.map(parse_one, keys, chunksize=20))


def filing_status(result: ParsedPtr | None) -> str:
    """parsed, no_text, no_trades or failed (see the top of this file)."""
    if result is None:
        return "failed"
    if result.text_chars == 0:
        return "no_text"
    return "parsed" if result.trades else "no_trades"


def date_problem(trade_date: str, notification_date: str, filing_date: str) -> str:
    """Describe dates that can't all be right. ISO dates sort like text, so they compare directly."""
    if trade_date and trade_date > filing_date:
        return "trade date is after the filing date"
    if trade_date and notification_date and trade_date > notification_date:
        return "trade date is after the notification date"
    return ""


def build_tables(index: pd.DataFrame, results: list[tuple[ParsedPtr | None, str]]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Combine the index with the parse results. Returns (trades, filings)."""
    # One display name per filer: the suffix ("Jr.") is present in some filings and missing in others.
    names = full_names(index).groupby([index[c] for c in FILER_KEY]).transform("first")
    filings = pd.DataFrame({
        "doc_id": index["DocID"], "index_year": index["index_year"], "filer": names,
        "state_district": index["StateDst"],
        "filing_date": pd.to_datetime(index["FilingDate"], format="%m/%d/%Y").dt.strftime("%Y-%m-%d"),
    })
    trade_rows: list[dict[str, object]] = []
    outcome_rows: list[dict[str, object]] = []
    for filing, (result, error) in zip(filings.to_dict("records"), results):
        rows = []
        for number, trade in enumerate(result.trades if result else [], start=1):
            problems = trade_problems(trade)
            odd_dates = date_problem(trade["trade_date"], trade["notification_date"], filing["filing_date"])
            notes = [f"missing or unreadable: {', '.join(problems)}"] if problems else []
            notes += [odd_dates] if odd_dates else []
            rows.append({"trade_id": f"{filing['doc_id']}-{number:03d}", **filing, **trade,
                         "problem": "; ".join(notes)})
        trade_rows += rows
        outcome_rows.append({
            "status": filing_status(result), "reason": error, "pages": result.pages if result else 0,
            "text_chars": result.text_chars if result else 0, "trades": len(rows),
            "date_pairs": result.date_pairs if result else 0,
            "trades_with_problems": sum(bool(row["problem"]) for row in rows),
        })
    trades = pd.DataFrame(trade_rows, columns=["trade_id", *FILING_COLUMNS, *TRADE_FIELDS, "problem"])
    return trades, pd.concat([filings, pd.DataFrame(outcome_rows)], axis=1)


def coverage(filings: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """Per group: PTRs, how many ended in each status, trades found, and the share that are scans."""
    grouped = filings.groupby(by, sort=True)
    out = pd.DataFrame({
        "ptrs": grouped.size(),
        **{name: (filings["status"] == name).groupby([filings[c] for c in by]).sum() for name in STATUSES},
        "trades": grouped["trades"].sum(),
    })
    out["share_no_text"] = (out["no_text"] / out["ptrs"]).round(3)
    return out.reset_index()


def log_outcomes(trades: pd.DataFrame, filings: pd.DataFrame) -> None:
    """Write this run's skips, failures and odd trades to logs/parse_ptrs.csv, replacing the last run's."""
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / f"{LOG_NAME}.csv").write_text(",".join(LOG_COLUMNS) + "\n", encoding="utf-8")
    reasons = {"no_text": ("skipped", "scanned PDF with no text; needs OCR"),
               "no_trades": ("skipped", "PDF has text but no trades were found")}
    for row in filings[filings["status"] != "parsed"].itertuples():
        status, reason = reasons.get(row.status, ("failed", row.reason))
        log_issue(LOG_NAME, "parse_pdf", f"{row.index_year}/{row.doc_id}", status, reason)
    for row in filings[filings["trades"] != filings["date_pairs"]].itertuples():
        log_issue(LOG_NAME, "count_check", f"{row.index_year}/{row.doc_id}", "failed",
                  f"parsed {row.trades} trades but the text has {row.date_pairs} 'type date date' lines")
    for row in trades[trades["problem"] != ""].itertuples():
        log_issue(LOG_NAME, "check_trade", row.trade_id, "kept", row.problem)


def main() -> int:
    """Parse everything, save the tables, print the checks. Returns 1 if a check failed."""
    index = pd.read_csv(PTR_INDEX_PATH, dtype=str, keep_default_na=False)
    print(f"Parsing {len(index):,} PTR PDFs (about 2-4 minutes)...", flush=True)
    results = parse_all([(int(year), doc_id) for year, doc_id in zip(index["index_year"], index["DocID"])])
    trades, filings = build_tables(index, results)
    log_outcomes(trades, filings)

    by_year = coverage(filings, ["index_year"])
    by_filer = coverage(filings, ["filer", "state_district"]).sort_values(
        ["no_text", "filer"], ascending=[False, True])
    for table, path in [(trades, TRADES_PATH), (filings, FILINGS_PATH),
                        (by_year, COVERAGE_YEAR_PATH), (by_filer, COVERAGE_FILER_PATH)]:
        table.to_csv(path, index=False)
        print(f"{relative_to_root(path)}: {len(table):,} rows x {table.shape[1]} columns")

    counts = filings["status"].value_counts().reindex(STATUSES, fill_value=0)
    mismatched = int((filings["trades"] != filings["date_pairs"]).sum())
    print("\nPTRs by status: " + ", ".join(f"{name} {n:,}" for name, n in counts.items()))
    print(f"Trades: {len(trades):,}; counted a second way: {filings['date_pairs'].sum():,} "
          f"({mismatched} PTRs disagree)")
    print("By type: " + ", ".join(f"{k} {v:,}" for k, v in trades["transaction_type"].value_counts().items()))
    print(f"Without a ticker: {(trades['ticker'] == '').sum():,}")
    print(f"Amended or deleted: {trades['filing_status'].str.lower().isin(['amended', 'deleted']).sum():,}")
    print(f"Trades with an odd or missing value: {(trades['problem'] != '').sum():,} "
          f"(kept; listed in {relative_to_root(config.LOG_DIR / f'{LOG_NAME}.csv')})")
    print("\nCoverage by year:")
    print(by_year.to_string(index=False))
    return 1 if counts["failed"] or counts["no_trades"] or mismatched else 0


if __name__ == "__main__":
    sys.exit(main())
