# Data

Nothing in `data/raw/` or `data/processed/` is committed to git. Everything here can be rebuilt from public sources by running the scripts in `src/`.

## How to regenerate

From the project root, with the virtual environment active and `.env` filled in (see `.env.example`):

```bash
python -m src.smoke_test          # one index year + one PDF, end to end
python -m src.build_ptr_index     # 2015-2026 indexes -> ptr_index.csv
python -m src.check_pdf_sample    # sample PDFs by DocID prefix (--prefix 8 or 9): text layer or scan? + download estimate
python -m src.download_ptrs       # every PTR PDF (~2 h at 1 request/s; resumable, --limit N for a trial)
python -m src.build_trades        # parse every e-filed PDF into trades (a few minutes, no downloads)
python -m src.clean_trades        # corrections, double reports, stock/option/bond labels (under a minute, no downloads)
python -m src.dashboard_data      # summary CSVs for the dashboard -> reports/dashboard/
```

The scripts cache what they download: a file that already exists in `data/raw/` is skipped, so rerunning is safe and does not hit the source again. To force a fresh download, delete the file first.

## What lives where

| Path | Contents | Source |
|---|---|---|
| `data/raw/house/<YEAR>FD.zip` | House Clerk yearly financial-disclosure index | https://disclosures-clerk.house.gov/public_disc/financial-pdfs/ |
| `data/raw/house/<YEAR>FD/` | Unzipped index (`<YEAR>FD.xml`, `<YEAR>FD.txt`) | from the zip above |
| `data/raw/house/ptr/<YEAR>/<DocID>.pdf` | Individual Periodic Transaction Report PDFs | https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/ |
| `data/processed/ptr_index.csv` | Every PTR row from the 2015-2026 indexes, original fields plus `index_year` and `pdf_url` (all text: read with `dtype=str`) | `src/build_ptr_index.py` |
| `data/processed/ptr_index_by_year.csv` | Per year: all filings, PTRs, distinct filers, DocIDs starting with 8 | `src/build_ptr_index.py` |
| `data/processed/ptr_download_by_year.csv` | Per year: PTRs, already on disk / downloaded / failed / not attempted, PDFs on disk and MB | `src/download_ptrs.py` |
| `data/processed/trades_raw.csv` | One row per trade from the e-filed PTRs: all asset types, amended and deleted rows kept, plus the raw text of each cleaned value | `src/build_trades.py` |
| `data/processed/trades_clean.csv` | The raw table after corrections and double reports are applied, plus columns saying what was replaced, what repeats and which rows can go in the stock tests (`stock_test`) | `src/clean_trades.py` |
| `data/processed/filings_parsed.csv` | One row per PTR: parsed, no_text (scan), no_trades or failed, with its trade count | `src/build_trades.py` |
| `data/processed/coverage_by_year.csv`, `coverage_by_filer.csv` | PTRs, parsed, scanned and trades, per index year and per filer | `src/build_trades.py` |
| `data/processed/logs/*.csv` | Log of every skipped, failed or retried item, with the reason | generated |

## Download rules

- Official sources only, at most 1 request per second.
- Requests send a descriptive User-Agent with a contact email (`CONTACT_EMAIL` in `.env`).
- Failed requests are retried with backoff. Access controls (403s, captchas, bot checks) are never worked around: the item is logged as failed and skipped.
- The Senate eFD site is never accessed programmatically.
