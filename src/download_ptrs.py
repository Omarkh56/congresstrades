"""Download every PTR PDF listed in data/processed/ptr_index.csv (Week 1, Part B).

Run from the project root:
    python -m src.download_ptrs              # every PDF not yet on disk
    python -m src.download_ptrs --limit 20   # at most 20 new downloads (a trial run)

Resumable: PDFs already in data/raw/house/ptr/<year>/ are skipped, so after an
interruption just run it again. One shared PoliteSession keeps it to at most one
request per second. Prints a progress line every 100 PTRs, logs every skip and
failure to data/processed/logs/downloads.csv, and ends with per-year totals,
also saved to data/processed/ptr_download_by_year.csv.

Stops early after 10 failures in a row: that usually means the site is refusing
requests or is down, and we don't keep knocking.
"""

from __future__ import annotations

import argparse
import sys
import time

import pandas as pd

from src.build_ptr_index import OUTPUT_PATH as PTR_INDEX_PATH
from src.config import DATA_PROCESSED, relative_to_root
from src.fetch import MIN_SECONDS_BETWEEN_REQUESTS, PoliteSession
from src.logs import log_issue
from src.ptr_pdf import download_ptr_pdf, ptr_pdf_path

SUMMARY_PATH = DATA_PROCESSED / "ptr_download_by_year.csv"
PROGRESS_EVERY = 100
MAX_FAILURES_IN_A_ROW = 10
OUTCOMES = ["already_on_disk", "downloaded", "failed", "not_attempted"]


def format_duration(seconds: float) -> str:
    """Seconds as "1h 05m" or "3m 20s"."""
    seconds = int(round(max(seconds, 0)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m {secs:02d}s"


def print_progress(outcomes: list[str], total: int, attempted: int, to_try: int, elapsed: float) -> None:
    """One progress line: position, counts so far, time spent and time left."""
    done = len(outcomes)
    seconds_per_file = elapsed / attempted if attempted else MIN_SECONDS_BETWEEN_REQUESTS
    left = (to_try - attempted) * seconds_per_file
    print(f"[{done:>5,}/{total:,}] {done / total:6.1%} | downloaded {outcomes.count('downloaded'):,} | "
          f"failed {outcomes.count('failed'):,} | already on disk {outcomes.count('already_on_disk'):,} | "
          f"elapsed {format_duration(elapsed)} | left ~{format_duration(left)}", flush=True)


def download_all(ptr_index: pd.DataFrame, session: PoliteSession, limit: int | None = None) -> list[str]:
    """Download every PDF not yet on disk. Returns one outcome per PTR, in index order.

    Outcomes: "already_on_disk", "downloaded", "failed", or "not_attempted"
    (the --limit was reached, the run stopped early, or it was interrupted).
    """
    pairs = list(zip(ptr_index["index_year"].astype(int), ptr_index["DocID"]))
    total = len(pairs)
    missing = sum(not ptr_pdf_path(year, doc_id).exists() for year, doc_id in pairs)
    to_try = missing if limit is None else min(limit, missing)
    outcomes: list[str] = []
    attempted = failures_in_a_row = 0
    stop_reason = ""
    started = time.monotonic()

    try:
        for year, doc_id in pairs:
            if ptr_pdf_path(year, doc_id).exists():
                download_ptr_pdf(year, doc_id, session, quiet=True)  # no request; logs the skip
                outcomes.append("already_on_disk")
            elif stop_reason or attempted >= to_try:
                outcomes.append("not_attempted")
            else:
                attempted += 1
                ok = download_ptr_pdf(year, doc_id, session, quiet=True) is not None
                outcomes.append("downloaded" if ok else "failed")
                failures_in_a_row = 0 if ok else failures_in_a_row + 1
                if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                    stop_reason = f"{MAX_FAILURES_IN_A_ROW} failures in a row"
                    print(f"\nSTOPPING: {stop_reason}. Reasons are in data/processed/logs/downloads.csv.", flush=True)
            if len(outcomes) % PROGRESS_EVERY == 0 or len(outcomes) == total:
                print_progress(outcomes, total, attempted, to_try, time.monotonic() - started)
    except KeyboardInterrupt:
        stop_reason = "interrupted"
        print("\nInterrupted. Run the same command again to resume.", flush=True)

    outcomes += ["not_attempted"] * (total - len(outcomes))
    not_attempted = outcomes.count("not_attempted")
    if not_attempted:
        reason = stop_reason or f"--limit {limit} reached"
        log_issue("downloads", "download", f"{not_attempted:,} PTR PDFs", "skipped", f"not attempted: {reason}")
    return outcomes


def summarize(ptr_index: pd.DataFrame, outcomes: list[str]) -> pd.DataFrame:
    """Per index year: PTRs, outcome counts, PDFs now on disk and their size in MB."""
    df = ptr_index[["index_year", "DocID"]].assign(outcome=outcomes)
    paths = [ptr_pdf_path(int(y), d) for y, d in zip(df["index_year"], df["DocID"])]
    df["bytes"] = [p.stat().st_size if p.exists() else 0 for p in paths]

    table = pd.crosstab(df["index_year"], df["outcome"]).reindex(columns=OUTCOMES, fill_value=0)
    table.insert(0, "ptrs", df.groupby("index_year").size())
    table["on_disk"] = (df["bytes"] > 0).groupby(df["index_year"]).sum()
    table["mb_on_disk"] = df.groupby("index_year")["bytes"].sum() / 1024**2
    table.loc["all years"] = table.sum()
    table["mb_on_disk"] = table["mb_on_disk"].round(1)
    return table


def main(argv: list[str] | None = None) -> int:
    """Download missing PTR PDFs, then print and save per-year totals. Returns 1 if anything failed."""
    parser = argparse.ArgumentParser(description="Download every PTR PDF in ptr_index.csv (resumable).")
    parser.add_argument("--limit", type=int, help="download at most this many new PDFs (for a trial run)")
    args = parser.parse_args(argv)

    ptr_index = pd.read_csv(PTR_INDEX_PATH, dtype=str, keep_default_na=False)
    session = PoliteSession()
    print(f"PTRs in the index: {len(ptr_index):,}. Downloading the missing PDFs, at most 1 request per second"
          + (f", up to {args.limit}" if args.limit is not None else "") + ".", flush=True)

    outcomes = download_all(ptr_index, session, limit=args.limit)
    summary = summarize(ptr_index, outcomes)
    DATA_PROCESSED.mkdir(parents=True, exist_ok=True)
    summary.to_csv(SUMMARY_PATH, index_label="index_year")

    print(f"\nPer year (saved to {relative_to_root(SUMMARY_PATH)}):")
    print(summary.to_string())
    if session.request_seconds:
        times = session.request_seconds
        print(f"\nRequests: {len(times):,} | average {sum(times) / len(times):.2f} s | slowest {max(times):.2f} s"
              f" | retries {session.retries:,}")
    failed = [f"{y}/{d}" for y, d, o in zip(ptr_index["index_year"], ptr_index["DocID"], outcomes) if o == "failed"]
    if failed:
        print(f"Failed ({len(failed):,}), first 10: {', '.join(failed[:10])}. Reasons: data/processed/logs/downloads.csv")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
