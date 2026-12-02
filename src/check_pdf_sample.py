"""Check whether a small, reproducible sample of PTR PDFs has a text layer,
then estimate how long downloading every PTR would take.

Run from the project root:
    python -m src.check_pdf_sample                                   # DocIDs starting with 8
    python -m src.check_pdf_sample --prefix 9 --years 2015 2018 2026
Needs data/processed/ptr_index.csv (python -m src.build_ptr_index).

Picks one PTR per year whose DocID starts with --prefix (random within the
year, fixed seed). By default the years are the earliest and the latest that
have that prefix. Downloads them (cached), compares them with the e-filed PTR
from the smoke test, and saves page 1 of every scan as a PNG in
data/processed/pdf_renders/ so it can be looked at.
"""

from __future__ import annotations

import argparse
import sys
from statistics import mean

import pandas as pd

from src.build_ptr_index import OUTPUT_PATH as PTR_INDEX_PATH
from src.config import DATA_PROCESSED, relative_to_root
from src.fetch import MIN_SECONDS_BETWEEN_REQUESTS, PoliteSession
from src.logs import log_issue
from src.ptr_pdf import (
    download_ptr_pdf,
    extract_pdf_text,
    ptr_pdf_path,
    render_page,
    says_ptr,
    text_layer_summary,
)

SEED = 42
PREFIX = "8"
REFERENCE_DOC = ("2024", "20024277")  # e-filed PTR from the smoke test, for comparison
N_TEXT_LINES = 8
RENDER_DIR = DATA_PROCESSED / "pdf_renders"


def pick_sample(ptr_index: pd.DataFrame, prefix: str = PREFIX, seed: int = SEED,
                years: list[int] | None = None) -> pd.DataFrame:
    """One random PTR (fixed seed) with this DocID prefix from each year.

    years defaults to the earliest and the latest year that have the prefix.
    A requested year with no such PTR is printed, logged and skipped.
    """
    candidates = ptr_index[ptr_index["DocID"].str.startswith(prefix)]
    available = sorted(candidates["index_year"].unique(), key=int)
    if years is None:
        chosen = [available[0], available[-1]] if len(available) > 1 else available
    else:
        chosen = [str(year) for year in years]
    picks = []
    for year in chosen:
        pool = candidates[candidates["index_year"] == year]
        if pool.empty:
            print(f"No PTRs with a DocID starting {prefix!r} in {year}; skipped")
            log_issue("pdf_sample", "pick_sample", f"prefix {prefix} / {year}", "skipped",
                      "no PTRs with that DocID prefix in that index year")
            continue
        picks.append(pool.sample(n=1, random_state=seed))
    return pd.concat(picks) if picks else candidates.head(0)


def describe_pdf(year: str, doc_id: str) -> dict[str, object]:
    """Text-layer summary, PTR-title check, file size and the first lines of text for one cached PDF."""
    path = ptr_pdf_path(int(year), doc_id)
    summary = text_layer_summary(path)
    text, _ = extract_pdf_text(path)
    first_lines = [line for line in text.splitlines() if line.strip()][:N_TEXT_LINES]
    return {"index_year": year, "DocID": doc_id, **summary, "says_ptr": says_ptr(text),
            "size_kb": round(path.stat().st_size / 1024), "first_lines": first_lines}


def average_size_kb_by_prefix(ptr_index: pd.DataFrame) -> dict[str, tuple[float, int]]:
    """(average size in KB, number of files) of the PDFs already on disk, per DocID first character."""
    sizes: dict[str, list[float]] = {}
    for year, doc_id in zip(ptr_index["index_year"], ptr_index["DocID"]):
        path = ptr_pdf_path(int(year), doc_id)
        if path.exists():
            sizes.setdefault(doc_id[0], []).append(path.stat().st_size / 1024)
    return {prefix: (mean(values), len(values)) for prefix, values in sizes.items()}


def estimate_download(ptr_index: pd.DataFrame, request_seconds: list[float]) -> None:
    """Print time and disk estimates for downloading every PTR PDF not yet on disk.

    Each request starts at least MIN_SECONDS_BETWEEN_REQUESTS after the previous
    one started, so a file takes max(1 s, its own download time). Disk space uses
    the average size per DocID prefix; a prefix with no sample on disk borrows the
    largest known average, to err on the high side.
    """
    on_disk = [ptr_pdf_path(int(y), d).exists() for y, d in zip(ptr_index["index_year"], ptr_index["DocID"])]
    remaining = ptr_index[[not exists for exists in on_disk]]
    n = len(remaining)

    per_file = [max(MIN_SECONDS_BETWEEN_REQUESTS, s) for s in request_seconds] or [MIN_SECONDS_BETWEEN_REQUESTS]
    print(f"\nPTR PDFs in the index: {len(ptr_index):,} | already on disk: {sum(on_disk)} | to download: {n:,}")
    if request_seconds:
        print("Measured download times this run: " + ", ".join(f"{s:.2f} s" for s in request_seconds))
    else:
        print("No new downloads this run, so no measured times; using the 1-second floor.")
    for name, seconds in [("fastest", min(per_file)), ("average", mean(per_file)), ("slowest", max(per_file))]:
        total = n * seconds
        print(f"  at the {name} measured pace ({seconds:.2f} s/file): {total / 3600:.1f} h ({total / 60:,.0f} min)")

    size_stats = average_size_kb_by_prefix(ptr_index)
    avg_kb = {prefix: kb for prefix, (kb, _) in size_stats.items()}
    fallback = max(avg_kb.values())
    counts = remaining["DocID"].str[0].value_counts()
    total_mb = sum(count * avg_kb.get(prefix, fallback) for prefix, count in counts.items()) / 1024
    print("Average size on disk by DocID prefix: "
          + ", ".join(f"{p}: {kb:,.0f} KB (n={k})" for p, (kb, k) in sorted(size_stats.items())))
    missing_prefixes = sorted(set(counts.index) - set(avg_kb))
    if missing_prefixes:
        print(f"No sample on disk for prefix {missing_prefixes}; assumed {fallback:,.0f} KB each")
    print(f"Estimated disk space for the rest: {total_mb:,.0f} MB")


def main(argv: list[str] | None = None) -> int:
    """Download the sample, describe each PDF next to the reference, render scans, then estimate the full download."""
    parser = argparse.ArgumentParser(description="Check a reproducible sample of PTR PDFs for a text layer.")
    parser.add_argument("--prefix", default=PREFIX, help=f"DocID prefix to sample (default {PREFIX!r})")
    parser.add_argument("--years", type=int, nargs="+",
                        help="index years to take one PDF from each (default: earliest and latest with the prefix)")
    args = parser.parse_args(argv)

    ptr_index = pd.read_csv(PTR_INDEX_PATH, dtype=str)
    sample = pick_sample(ptr_index, prefix=args.prefix, years=args.years)
    session = PoliteSession()

    years_text = ", ".join(sample["index_year"]) or "none"
    print(f"Sample: DocIDs starting with {args.prefix!r}, years {years_text}, seed {SEED}")
    results = []
    for row in sample.itertuples(index=False):
        print(f"\n{row.index_year} {row.DocID}: {row.First} {row.Last} ({row.StateDst}), filed {row.FilingDate}")
        if download_ptr_pdf(int(row.index_year), row.DocID, session) is None:
            continue
        results.append(describe_pdf(row.index_year, row.DocID))
    results.append(describe_pdf(*REFERENCE_DOC))

    for result in results:
        tag = " (reference: e-filed, from the smoke test)" if result["DocID"] == REFERENCE_DOC[1] else ""
        print(f"\n--- {result['index_year']}/{result['DocID']}{tag} ---")
        print(f"pages {result['pages']} | text chars {result['text_chars']:,} | images {result['images']} | "
              f"largest image covers {result['largest_image_coverage']:.0%} of its page | "
              f"{result['size_kb']:,} KB | verdict: {result['label']} | "
              f"says Periodic Transaction Report: {result['says_ptr']}")
        print("first lines of text:", *(result["first_lines"] or ["(none)"]), sep="\n  ")
        if str(result["label"]).startswith("scan"):
            png = render_page(ptr_pdf_path(int(result["index_year"]), str(result["DocID"])),
                              RENDER_DIR / f"{result['index_year']}_{result['DocID']}_page1.png")
            print(f"page 1 rendered: {relative_to_root(png)}")

    estimate_download(ptr_index, session.request_seconds)
    return 0 if len(results) == len(sample) + 1 else 1


if __name__ == "__main__":
    sys.exit(main())
