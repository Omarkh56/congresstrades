"""Offline tests for the PTR parser, using three real public filings in tests/fixtures/.

20002483 (2015): the oldest layout, with one new and one deleted row.
20017738 (2020): 20 trades over 3 pages, with amounts and tickers wrapped onto a second line.
20035365 (2026): the newest layout, where detail labels are padded with NUL characters.
The expected values were read off the PDFs, not copied from the parser's output.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from src import build_trades
from src.parse_ptr import (ParsedPtr, amount_band, iso_date, parse_ptr, ticker_and_code, trade_problems,
                           transaction_type)

FIXTURES = Path(__file__).parent / "fixtures"


def test_old_layout_with_a_deleted_row() -> None:
    result = parse_ptr(FIXTURES / "20002483.pdf")
    assert [t["filing_status"] for t in result.trades] == ["New", "Deleted"]
    assert [t["original_id"] for t in result.trades] == ["", "2000006353"]  # only corrections print an ID
    assert {t["ticker"] for t in result.trades} == {"COP"}
    assert {t["trade_date"] for t in result.trades} == {"2015-01-29"}


def test_wrapped_rows_over_three_pages() -> None:
    result = parse_ptr(FIXTURES / "20017738.pdf")
    assert len(result.trades) == result.date_pairs == 20
    first = result.trades[0]
    assert first["asset"].startswith("American Airlines Group, Inc.")
    assert (first["ticker"], first["asset_code"]) == ("AAL", "ST")
    assert (first["amount_low"], first["amount_high"]) == (15001, 50000)
    assert result.trades[2]["transaction_type"] == "partial_sale"
    assert [t["page"] for t in result.trades].count(1) == 7
    assert not any(trade_problems(t) for t in result.trades)


def test_newest_layout_reads_detail_lines() -> None:
    result = parse_ptr(FIXTURES / "20035365.pdf")
    assert [(t["ticker"], t["transaction_type"], t["trade_date"]) for t in result.trades] == [
        ("ALL", "sale", "2026-08-12"), ("EQIX", "purchase", "2026-08-07")]
    assert {t["filing_status"] for t in result.trades} == {"New"}
    assert {t["subholding_of"] for t in result.trades} == {"Merrill Lynch SIMPLE Managed Account"}


@pytest.mark.parametrize("text, expected", [
    ("$1,001 - $15,000", (1001, 15000)),
    ("Over $50,000,000", (50_000_000, None)),
    ("Spouse/DC Over $1,000,000", (1_000_000, None)),
    ("$505.24", (505.24, 505.24)),
    ("$.01", (0.01, 0.01)),
    ("", (None, None)),
])
def test_amount_band(text: str, expected: tuple[float | None, float | None]) -> None:
    assert amount_band(text) == expected


@pytest.mark.parametrize("asset, expected", [
    ("Albemarle Corporation (AlB) [ST]", ("ALB", "ST")),
    ("Berkshire Hathaway Inc. (BRK.B) [sT]", ("BRK.B", "ST")),
    ("Bitcoin (CRYPTO:BTC) [CT]", ("BTC", "CT")),
    ("US TREASURY BILL DUE 9/15/22 (912796U49) [GS]", ("", "GS")),
    ("AIX Ventures Fund II, LP (GLAS Funds, LP) [HN]", ("", "HN")),
    ("Tree.com", ("", "")),
])
def test_ticker_and_code(asset: str, expected: tuple[str, str]) -> None:
    assert ticker_and_code(asset) == expected


def test_dates_and_types() -> None:
    assert iso_date("7/6/2016") == "2016-07-06"
    assert iso_date("02/30/2020") == ""
    assert transaction_type("s (partial)") == "partial_sale"
    assert transaction_type("X") == ""


def test_build_tables_keeps_scans_failures_and_odd_dates() -> None:
    index = pd.DataFrame({"First": ["Jane"] * 3, "Last": ["Doe"] * 3, "Suffix": [""] * 3, "StateDst": ["CA01"] * 3,
                          "FilingDate": ["11/30/2020"] * 3, "DocID": ["20017738", "8000001", "20000002"],
                          "index_year": ["2020"] * 3})
    parsed = parse_ptr(FIXTURES / "20017738.pdf")
    parsed.trades[0]["trade_date"] = "3031-04-30"
    trades, filings = build_trades.build_tables(
        index, [(parsed, ""), (ParsedPtr(pages=1), ""), (None, "ValueError: broken")])
    assert filings["status"].tolist() == ["parsed", "no_text", "failed"]
    assert len(trades) == 20 and trades["trade_id"].is_unique
    assert trades["problem"].tolist() == ["trade date is after the filing date"] + [""] * 19
    cover = build_trades.coverage(filings, ["index_year"]).iloc[0]
    assert (cover["ptrs"], cover["parsed"], cover["no_text"], cover["failed"], cover["trades"]) == (3, 1, 1, 1, 20)
