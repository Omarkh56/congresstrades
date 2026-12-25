# Do Politicians Beat the Market?

Portfolio project for a Data & Business Analytics student. Claude writes the code; the student reviews it, so every piece of code needs a plain-language explanation.

## Project

Test whether US members of Congress earn abnormal returns on their disclosed stock trades (STOCK Act Periodic Transaction Reports, "PTRs"). Three tests:

1. **Overall:** do purchases beat a risk-adjusted benchmark (Fama-French 5 factors + momentum)?
2. **Committee:** are trades in industries a member's committee oversees more profitable than their other trades?
3. **Copy after disclosure:** how much edge is left if you buy on the disclosure date instead of the trade date?

**Scope for v1:** House of Representatives only, filings 2015–2026, common stock with a ticker. Senate data comes later via an API.

## Rules for every session

- Before writing code, propose a short plan and wait for approval.
- Work in small steps. After each new file or function, explain what it does and why, in plain language.
- Logic lives in `src/` as functions with docstrings and type hints. Notebooks are only for exploration and figures.
- Every script must be safe to rerun: cache downloads in `data/raw` and skip files that already exist.
- Polite downloading: official sources only, at most 1 request per second, a descriptive User-Agent with the contact email (`CONTACT_EMAIL` in `.env`), retries with backoff.
- Never access the Senate eFD site programmatically. Never try to get around access controls, captchas or bot protection on any site.
- Never commit secrets; read keys from `.env`.
- Log anything skipped or failed, with the reason, to a CSV in `data/processed/logs/`.
- End every task with a short report: what changed, the numbers from the checks, anything that didn't work, and what you'd do next.

## Working notes

- Python 3.13 (Homebrew) in `.venv/`. The system `/usr/bin/python3` is 3.9 and is not used.
- Run modules from the project root as packages, e.g. `.venv/bin/python -m src.smoke_test`; tests with `.venv/bin/python -m pytest`.
- All HTTP downloads go through `src/fetch.py` (rate limit, User-Agent, retries, cache skip, logging). Don't call `requests` directly elsewhere.
- Git identity is set for this repo only. Commit only when asked.
- `grep` in this shell is aliased to `ugrep`; patterns may behave differently.
- Dashboard: `src/dashboard_data.py` writes the summary CSVs in `reports/dashboard/` that feed the "House PTR Inventory" dashboard on claude.ai. To refresh it, rerun the script and re-upload the changed CSVs to that dashboard.

## Data facts

- House index XML: root `<FinancialDisclosure>`, one `<Member>` per filing with fields Prefix, Last, First, Suffix, FilingType, StateDst, Year, FilingDate (M/D/YYYY), DocID. Same fields in every year 2015-2026.
- PTRs are `FilingType == "P"`. Confirmed on one sample PDF only. The other 11 codes (C, X, O, A, D, W, H, T, B, G, E) are not yet verified.
- 2015-2026: 7,753 PTRs (`data/processed/ptr_index.csv`), DocIDs unique across years. The 2026 index was downloaded 2026-11-29 and is cached, so it's frozen at that date.
- `Year` is NOT always the filing year: 164 PTRs (2.1%, all paper filings) were filed in a later year than the index that lists them. The PDF URL uses the index year (confirmed for a 2018 index / 2020 filing). Use `FilingDate` as the public disclosure date.
- Three DocID shapes: 8-digit starting `2` (5,722; e-filed, all have a text layer), 7-digit starting `8` (594; 2018-2026) and 7-digit starting `9` (1,437; mostly 2015-2019, again in 2025-2026). Every 8- and 9-series PDF was opened by the parser and none has any text, so all 2,031 paper-style PTRs (26.2%) are scans that need OCR.
- What the scans look like (5 viewed, page 1 renders in `data/processed/pdf_renders/`): all are the paper "Periodic Transaction Report" form, and 3 of 5 are rotated 90 degrees. Asset names are mostly typed, but transaction type and amount band are hand-drawn X marks in checkbox columns. One (8216835, an amendment) is fully handwritten, with a handwritten note. Some PTRs list no trades at all ("Nothing to report for July 2026"). OCR alone is not enough: it also needs rotation fixing and checkbox detection.
- All 7,753 PTR PDFs are downloaded (`src/download_ptrs.py`, finished 2026-12-02): 609.5 MB in `data/raw/house/ptr/<index_year>/`, 0 failures, 0 retries, every file checked to start with `%PDF`. Smallest is 19 KB, median 61 KB, largest 2.1 MB. Requests average 0.07 s, so the 1 request/second limit sets the pace (2h 05m for 7,453 files). Run long downloads under `caffeinate -is`, or the Mac sleeps mid-run.
- E-filed PTR text extracts cleanly with pdfplumber, except headings in a decorative font come out garbled. Rows look like `SP Albemarle Corporation (ALB) [ST] S 12/21/2023 01/08/2024 $1,001 - $15,000`; long rows wrap onto a second line, so line-by-line parsing is not enough.
- Part C (`src/parse_ptr.py`, `src/build_trades.py`): 56,070 trades from all 5,722 e-filed PTRs, 0 failures. 28,147 purchases, 20,104 sales, 7,259 partial sales, 560 exchanges. A second count from plain text lines agrees for every PTR. 20 random PDFs (seed 42, renders in `data/processed/pdf_renders/accuracy_check/`) were compared by eye: 265 of 265 trades match.
- Coverage gap: scans are 46% of 2015 PTRs, falling to 12% in 2026. 76 of 424 filers (1,626 PTRs) filed only on paper, so they have no trades in the table.
- The asset-type code (`[ST]`, `[OP]`, ...) only starts in 2018. For 2015-2017, stocks can only be told apart by matching tickers. 8,431 trades have no ticker (bonds, private funds, etc.).
- PDF fonts mix up letter case (`AlB` is ALB), so tickers are upper-cased; asset names and descriptions keep the odd case.
- 700 raw rows are marked Amended (648) or Deleted (52). They print the original transaction's ID (`original_id`), but New rows print no ID, so originals are matched on filer, asset, type, date, amount and owner. `original_id` rises with the filing date, so it is used to reject unlikely matches.
- Cleaning (`src/clean_trades.py`, approved 2026-12-25, e-filed PTRs only for v1): `trades_clean.csv` has 55,322 rows; 748 raw rows were removed, each with a reason in `logs/clean_trades.csv`. Corrections replaced or deleted 578 earlier rows, 51 deletion notices were dropped, and 119 trades were already in an earlier report. 112 amendments have no safe match and are kept (`correction_match` = "not found"), so a few may still double-count an original.
- Repeats inside one report are kept, because the PDFs print them that way: `repeat_in_report` marks 508 identical copies and about 1,270 that differ in account or notes. Rerun the main tests without them as a check.
- `stock_test` is True for 45,602 trades by 275 members. `stock_test_note` says why a row is left out. Many asset names that look like stocks are bonds according to the notes ("Maturity date is ..."), so never fill a ticker from the name alone. About 100 rows with a stock ticker and no `[OP]` code are options.
- Heavy traders: the top five members make 25% of the stock trades. Report the average per trade and the average per member, and repeat the test without those five.
- 226 trades have an odd value (225 have dates out of order, some with impossible years like 3031; one PTR, 20005968, has unreadable detail labels that ended up in the asset name). They are kept, flagged in the `problem` column and listed in `logs/parse_ptrs.csv`.
- Name fields are messy, e.g. First = "James E Hon" for Rep. Jim Banks.
- Prices: do not use yfinance. It impersonates a Chrome browser (curl_cffi) and Yahoo is not an official source, which breaks the download rules; it was removed from the project. Price data comes in Week 2, probably CRSP via the user's university WRDS access.
