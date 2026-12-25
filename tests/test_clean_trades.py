"""Offline tests for the cleaning rules, on small made-up tables. No files or downloads needed."""

from __future__ import annotations

import pandas as pd
import pytest

from src.build_trades import FILING_COLUMNS
from src.clean_trades import clean, is_debt, option_kind
from src.parse_ptr import TRADE_FIELDS

COLUMNS = ["trade_id", *FILING_COLUMNS, *TRADE_FIELDS, "problem"]


def trade(trade_id: str, filed: str = "2020-01-10", **changes: str) -> dict[str, str]:
    """One raw row: a plain Apple purchase, with any field overridden."""
    row = dict.fromkeys(COLUMNS, "")
    row |= {"trade_id": trade_id, "doc_id": trade_id.split("-")[0], "filer": "A Member", "state_district": "NY01",
            "filing_date": filed, "owner": "SELF", "asset": "Apple Inc. (AAPL) [ST]", "ticker": "AAPL",
            "asset_code": "ST", "transaction_type": "purchase", "trade_date": "2020-01-02",
            "notification_date": "2020-01-02", "amount_low": "1001.0", "amount_high": "15000.0",
            "amount_raw": "$1,001 - $15,000", "filing_status": "New"}
    return row | changes


def run(*rows: dict[str, str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Clean a few rows; the clean table comes back indexed by trade_id."""
    trades, log = clean(pd.DataFrame(rows, columns=COLUMNS))
    return trades.set_index("trade_id"), log


# An exact pair, so there is a known original_id to judge looser matches against.
ANCHOR = [trade("10-001", ticker="IBM", asset="IBM (IBM) [ST]"),
          trade("20-001", "2020-02-01", ticker="IBM", asset="IBM (IBM) [ST]", filing_status="Amended", original_id="100")]


def test_amendment_replaces_the_original() -> None:
    trades, _ = run(*ANCHOR)
    assert list(trades.index) == ["20-001"]
    assert trades.loc["20-001", ["replaces_trade_id", "correction_match"]].tolist() == ["10-001", "exact"]


def test_deletion_removes_both_rows() -> None:
    trades, log = run(trade("10-001"), trade("20-001", "2020-02-01", filing_status="Deleted", original_id="100"))
    assert trades.empty
    assert set(log["item"]) == {"10-001", "20-001"}


def test_deletion_spares_the_new_row_in_its_own_report() -> None:
    trades, _ = run(trade("20-001", "2020-02-01"),
                    trade("20-002", "2020-02-01", filing_status="Deleted", original_id="100"))
    assert list(trades.index) == ["20-001"]


@pytest.mark.parametrize("change, match", [
    ({"transaction_type": "sale"}, "transaction_type changed"),
    ({"amount_low": "15001.0"}, "amount_low changed"),
    ({"trade_date": "2020-01-05"}, "trade_date changed"),
    ({"trade_date": "2019-01-02"}, "trade_date changed"),  # wrong year
])
def test_one_changed_field_still_matches(change: dict[str, str], match: str) -> None:
    fix = trade("20-002", "2020-02-01", filing_status="Amended", original_id="101", **change)
    trades, _ = run(*ANCHOR, trade("10-002"), fix)
    assert trades.loc["20-002", "correction_match"] == match
    assert "10-002" not in trades.index


def test_two_changed_fields_do_not_match() -> None:
    fix = trade("20-002", "2020-02-01", filing_status="Amended", original_id="101",
                transaction_type="sale", amount_low="15001.0")
    trades, _ = run(*ANCHOR, trade("10-002"), fix)
    assert {"10-002", "20-002"} <= set(trades.index)
    assert trades.loc["20-002", "correction_match"] == "not found"


def test_second_correction_replaces_the_first() -> None:
    trades, _ = run(*ANCHOR, trade("30-001", "2020-03-01", ticker="IBM", asset="IBM (IBM) [ST]",
                                   filing_status="Amended", original_id="100", amount_low="50001.0"))
    assert list(trades.index) == ["30-001"]


def test_later_report_of_the_same_trade_is_removed() -> None:
    trades, log = run(trade("10-001"), trade("20-001", "2020-02-01"))
    assert list(trades.index) == ["10-001"]
    assert log["reason"].tolist() == ["already reported as 10-001"]


def test_same_trade_in_another_account_is_kept() -> None:
    trades, _ = run(trade("10-001"), trade("20-001", "2020-02-01", subholding_of="IRA"))
    assert len(trades) == 2


def test_repeats_inside_one_report_are_kept_and_flagged() -> None:
    trades, _ = run(trade("10-001"), trade("10-002"), trade("10-003", subholding_of="IRA"))
    assert trades["repeat_in_report"].tolist() == ["", "identical", "differs in account or notes"]


def test_two_copies_in_both_reports_leave_two() -> None:
    trades, _ = run(trade("10-001"), trade("10-002"), trade("20-001", "2020-02-01"), trade("20-002", "2020-02-01"))
    assert list(trades.index) == ["10-001", "10-002"]


def test_amending_one_of_two_equal_trades_keeps_both() -> None:
    trades, _ = run(trade("10-001"), trade("10-002"),
                    trade("20-001", "2020-02-01", filing_status="Amended", original_id="100"))
    assert len(trades) == 2
    assert "20-001" in trades.index


def test_new_row_beside_an_amended_copy_is_kept() -> None:
    trades, _ = run(trade("10-001"),
                    trade("20-001", "2020-02-01", filing_status="Amended", original_id="100"),
                    trade("20-002", "2020-02-01"))
    assert list(trades.index) == ["20-001", "20-002"]


@pytest.mark.parametrize("asset, notes, expected", [
    ("Apple Inc. (AAPL) [ST]", "Purchase of 50 call options with a strike price of $140", "option"),
    ("Apple Inc. (AAPL) [ST]", "Exercised 50 call options at a strike price of $130.", "option exercise"),
    ("S&P 500 SEP 16 1900 PUT", "", "option"),
    ("Crowdstrike Holdings, Inc. - Class A (CRWD) [ST]", "", ""),
    ("Global X NASDAQ-100 Covered Call ETF (QYLD) [ST]", "", ""),
    ("Fifth Third bancorp (FITB)", "SR NOTE CPN 4.900% DTD 06/05/14 CALL 09/30/19@ 100.000", ""),
])
def test_option_kind(asset: str, notes: str, expected: str) -> None:
    assert option_kind(asset, notes) == expected


def test_bond_notes() -> None:
    assert is_debt("Zimmer Biomet Hldgs Inc", "Maturity date is 3/19/2021, interest rate is 2.92%")
    assert not is_debt("iShares iBoxx Corporate Bond ETF (LQD)", "Bond ETF")
    assert not is_debt("Walt Disney Company (DIS)", "100% interest represents individually owned stock of Spouse")


def test_tickers_are_filled_only_when_clear() -> None:
    known = [trade(f"10-00{n}", ticker="PYPL", asset="PayPal Holdings, Inc. (PYPL)", asset_code="",
                   trade_date=f"2020-01-0{n}") for n in (1, 2)]
    blank = {"ticker": "", "asset_code": ""}
    trades, _ = run(*known, trade("10-003", asset="Paypal Holdings Inc", **blank),
                    trade("10-004", asset="Paypal Holdings Inc", description="Maturity date is 3/9/2030", **blank),
                    trade("10-005", asset="A Private Company LLC", **blank))
    assert trades["ticker"].tolist() == ["PYPL", "PYPL", "PYPL", "", ""]
    assert trades["stock_test"].tolist() == [True, True, True, False, False]
    assert trades["stock_test_note"].tolist()[3:] == ["bond", "no ticker"]
