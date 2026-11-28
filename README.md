# Do Politicians Beat the Market?

Do US members of Congress earn abnormal returns on the stock trades they disclose under the STOCK Act (Periodic Transaction Reports, "PTRs")?

**Scope (v1):** House of Representatives only, filings 2015–2026, common stock with a ticker. Senate data will be added later via an API.

## The three tests

1. **Overall:** Do purchases beat a risk-adjusted benchmark (Fama-French 5 factors + momentum)?
2. **Committee:** Are trades in industries a member's committee oversees more profitable than that member's other trades?
3. **Copy after disclosure:** How much of the edge is left if you buy on the disclosure date instead of the trade date?

## Project layout

```
data/raw/          downloaded source files (gitignored)
data/processed/    cleaned tables and logs (gitignored)
src/               all project logic (Python package)
notebooks/         exploration and figures only
reports/figures/   exported charts
tests/             pytest tests
```

## How to run

_To be written._
