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

## Data facts (verified in the setup smoke test, 2024 index)

- House index XML: root `<FinancialDisclosure>`, one `<Member>` per filing with fields Prefix, Last, First, Suffix, FilingType, StateDst, Year, FilingDate (M/D/YYYY), DocID.
- PTRs are `FilingType == "P"` (451 of 2,302 filings in 2024, 99 filers). Confirmed on one sample PDF only. The other 11 codes (C, X, O, A, D, W, H, T, B, G, E) are not yet verified.
- PTR DocIDs come in two shapes: 8-digit starting with `2` (394 in 2024) and 7-digit starting with `8` (57). Unverified guess: e-filed vs scanned paper. Check before parsing.
- E-filed PTR text extracts cleanly with pdfplumber, except headings in a decorative font come out garbled. Rows look like `SP Albemarle Corporation (ALB) [ST] S 12/21/2023 01/08/2024 $1,001 - $15,000`; long rows wrap onto a second line, so line-by-line parsing is not enough.
- Name fields are messy, e.g. First = "James E Hon" for Rep. Jim Banks.
- yfinance impersonates a Chrome browser (curl_cffi) and Yahoo is not an official source. That conflicts with the download rules, so plan to use EODHD for prices.
