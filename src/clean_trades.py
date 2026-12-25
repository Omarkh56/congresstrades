"""Clean the raw trades: apply corrections, remove double reports, mark what can be tested as a stock.

Run from the project root:   python -m src.clean_trades
Needs data/processed/trades_raw.csv (python -m src.build_trades), which is never changed.
Makes no downloads. Safe to rerun: it rebuilds the same files from scratch.

Writes to data/processed/:
  trades_clean.csv         the raw columns plus the ones listed in NEW_COLUMNS below
  logs/clean_trades.csv    every row removed and why, plus every correction we could not link

What it does, in order:
  1. Corrections. An "Amended" row replaces the trade it corrects; a "Deleted" row removes it.
     Reports don't say which trade a correction refers to, so we look for the same member and
     asset in an earlier report: first with every detail equal, then with one detail changed.
     No safe match: an Amended row is kept and flagged, a Deleted row is dropped and logged.
  2. Double reports. If a later report lists the same trade in the same account again, the later
     copy is removed. Repeats INSIDE one report are kept and flagged: the PDF really prints them
     more than once, and they may be separate orders.
  3. Tickers. A missing ticker is filled only when the asset's name or text gives it clearly.
  4. Stock test. stock_test says whether a row can go in the stock-return tests; stock_test_note
     says why not (an option, a bond, no ticker...).
"""

from __future__ import annotations

import re
import sys

import numpy as np
import pandas as pd

from src import config
from src.build_trades import TRADES_PATH
from src.config import DATA_PROCESSED, relative_to_root
from src.logs import LOG_COLUMNS, log_issue

CLEAN_PATH = DATA_PROCESSED / "trades_clean.csv"
LOG_NAME = "clean_trades"
NEW_COLUMNS = ["replaces_trade_id", "correction_match", "repeat_in_report", "ticker_source",
               "stock_test", "stock_test_note"]

MAX_DATE_SHIFT = 31  # days a corrected trade date may move and still count as the same trade
MAX_ID_GAP = 60      # days between a loose match's report and the date its original_id points to

# Codes that can be a listed share or fund. Blank: the form had no codes before 2018. OT is "other",
# which members use for ADRs and funds missing from the form's list. The price source has the last word.
STOCK_CODES = {"", "ST", "OT"}
CODE_NOTES = {"OP": "option", "GS": "bond", "CS": "bond", "AB": "bond", "CT": "crypto"}

OPTION = re.compile(r"(?<!CROWD)\bSTRIKE|\bCALLS?\b|\bPUTS?\b|\bOPTIONS?\b")
NOT_OPTION = re.compile(r"COVERED CALL ETF|OPTION CARE|CAPITAL CALL|AS AN OPTION|RESTRICTED STOCK UNIT"
                        r"|EXERCISE OF STOCK OPTION SHARES")
EXERCISE = re.compile(r"\bEXERCISED?\b")
DEBT = re.compile(r"\bBONDS?\b|\b(?:SR|SENIOR|TERM) NOTES?\b|\bCPN\b|\bCOUPON\b|\bMATUR(?:ES|ITY|ATION)\b"
                  r"|\bDUE DATE\b|FIXED INCOME|\.\d+% INTEREST")
FUND = re.compile(r"\bETFS?\b|\bETNS?\b|\bFUNDS?\b|EXCHANGE TRADED|\bISHARES\b")
CRYPTO = re.compile(r"\bBITCOIN\b(?! TR)|\bETHER(?:EUM|IUM)\b|\bSOLANA\b|\bRIPPLE\b|CRYPTO ?CURRENCY|VIRTUAL CURRENCY")
FILLER_WORDS = re.compile(
    r"\b(?:INC|INCCOM|INCORPORATED|CORP|CORPORATION|COMPANY|CO|COM|COMMON|STOCK|LTD|LIMITED|PLC|THE|NEW"
    r"|HLDGS?|HOLDINGS?|CLASS A|CL A|ORD|SHS|ADR|ADS|CMN|SPON|SPONSORED)\b")


def simple_name(asset: str) -> str:
    """An asset name without its ticker, code, punctuation and filler words, for comparing names."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", asset.upper())
    return " ".join(FILLER_WORDS.sub(" ", re.sub(r"[^A-Z0-9 ]", " ", text)).split())


def is_debt(asset: str, notes: str) -> bool:
    """True if the member's notes describe a bond. Funds that hold bonds don't count."""
    return bool(DEBT.search(notes.upper())) and not FUND.search(f"{asset} {notes}".upper())


def option_kind(asset: str, notes: str) -> str:
    """'option', 'option exercise' (shares bought at an old fixed price) or '' for anything else."""
    text = f"{asset} | {notes}".upper()
    if not OPTION.search(text) or NOT_OPTION.search(text) or is_debt(asset, notes):
        return ""
    return "option exercise" if EXERCISE.search(text) else "option"


def prepare(raw: pd.DataFrame) -> pd.DataFrame:
    """Add the helper columns (names start with _) that the steps below compare on."""
    df = raw.copy()
    df["_status"] = df["filing_status"].str.title().replace("", "New")
    df["_name"] = df["asset"].str.upper().str.replace(r"\[[^\]]*\]|[^A-Z0-9]", "", regex=True)
    df["_key"] = df["ticker"].where(df["ticker"] != "", df["_name"])
    df["_notes"] = df["description"] + " | " + df["comments"]
    df["_kind"] = [option_kind(a, n) for a, n in zip(df["asset"], df["_notes"])]
    df.loc[df["asset_code"] == "OP", "_kind"] = "option"
    df["_day"] = pd.to_datetime(df["trade_date"], errors="coerce")
    df["_filed"] = pd.to_datetime(df["filing_date"]).map(pd.Timestamp.toordinal)
    # The report a trade first appeared in. link_corrections' results move corrected rows back to it.
    df["_home_doc"], df["_home_filed"] = df["doc_id"], df["_filed"]
    return df


def match_level(row: pd.Series, others: pd.DataFrame) -> pd.Series:
    """How each candidate differs from the correction: exact, one field changed, or '' for no match."""
    same = {c: others[c] == row[c] for c in ["transaction_type", "amount_low", "owner"]}
    score = sum(s.astype(int) for s in same.values())
    same_date = others["trade_date"] == row["trade_date"]
    shift = (others["_day"] - row["_day"]).abs().dt.days
    level = pd.Series("", index=others.index)
    level[(score == 3) & (shift <= MAX_DATE_SHIFT)] = "trade_date changed"
    level[(score == 3) & (others["trade_date"].str[5:] == row["trade_date"][5:])] = "trade_date changed"
    for column, equal in same.items():
        level[same_date & (score == 2) & ~equal] = f"{column} changed"
    level[same_date & (score == 3)] = "exact"
    return level


def expected_filing_day(corrections: pd.DataFrame, exact: pd.DataFrame) -> pd.Series:
    """When each corrected trade was probably first filed, judged by its original_id.

    The House numbers trades in the order they are entered, so an ID close to another ID was filed
    at about the same time. Exact matches give known (ID, filing day) pairs; we interpolate between them.
    """
    known = exact.sort_values("id")
    days = known["filed"].rolling(9, center=True, min_periods=1).median()
    ids = pd.to_numeric(corrections["original_id"], errors="coerce")
    return pd.Series(np.interp(ids, known["id"], days), index=corrections.index)


def link_corrections(df: pd.DataFrame) -> pd.DataFrame:
    """Find the earlier row each Amended or Deleted row refers to.

    Returns one row per correction, indexed like df: original (row label or -1) and match.
    Each earlier row is used once at most. Exact matches are all settled before looser ones.
    """
    fixes = df[df["_status"] != "New"].sort_values(["_filed", "trade_id"])
    out = pd.DataFrame({"original": -1, "match": ""}, index=fixes.index)
    by_filer = dict(tuple(df.groupby(["filer", "state_district"])))
    used: set[int] = set()

    def settle(accept) -> None:
        """Link every still-open correction to its best unused candidate that accept() allows."""
        for i, row in fixes[out["original"].reindex(fixes.index) == -1].iterrows():
            pool = by_filer[(row["filer"], row["state_district"])]
            pool = pool[(pool["doc_id"] != row["doc_id"]) & (pool["_filed"] <= row["_filed"])
                        & ~pool.index.isin(used)]
            # Two reports filed on one day: only the lower DocID can be the earlier one.
            pool = pool[(pool["_filed"] < row["_filed"]) | (pool["doc_id"] < row["doc_id"])]
            level = accept(i, row, pool)
            pool = pool[level != ""]
            if pool.empty:
                continue
            best = pd.DataFrame({
                "level": level[level != ""],
                "other_note": pool["_notes"] != row["_notes"],
                "other_account": pool["subholding_of"] != row["subholding_of"],
                "shift": (pool["_day"] - row["_day"]).abs().dt.days,
                "filed": -pool["_filed"], "trade_id": pool["trade_id"],
            }).sort_values(["shift", "other_note", "other_account", "filed", "trade_id"]).iloc[0]
            out.loc[i] = [best.name, best["level"]]
            used.add(best.name)

    def same_id(i, row, pool):
        """A second correction of the same trade carries the same original_id as the first."""
        return (pool["original_id"] == row["original_id"]).map({True: "earlier correction", False: ""})

    def same_asset(row, pool):
        """Match levels for earlier New rows of the same asset; other rows get ''."""
        level = match_level(row, pool)
        return level.where((pool["_key"] == row["_key"]) & (pool["_status"] == "New"), "")

    settle(same_id)
    settle(lambda i, row, pool: same_asset(row, pool).where(lambda s: s == "exact", ""))
    linked = out[out["match"] == "exact"]
    if linked.empty:
        return out
    exact = pd.DataFrame({"id": pd.to_numeric(df.loc[linked.index, "original_id"]).to_numpy(),
                          "filed": df.loc[linked["original"], "_filed"].to_numpy()})
    expected = expected_filing_day(fixes, exact)
    settle(lambda i, row, pool: same_asset(row, pool).where((pool["_filed"] - expected[i]).abs() <= MAX_ID_GAP, ""))
    return out


def double_reports(df: pd.DataFrame) -> pd.Series:
    """For each row that repeats a trade from an earlier report, the trade_id it repeats.

    The account must match too, and for options the asset text and notes, since one ticker has many
    options. A trade listed twice in both reports loses two copies, not one or three. A corrected
    row counts as part of the report it corrects, so correcting one of two equal trades keeps both.
    """
    detail = (df["_name"] + df["_notes"]).where(df["_kind"] != "", "")
    same = [df[c] for c in ["filer", "state_district", "_key", "transaction_type", "trade_date",
                            "amount_low", "owner"]] + [df["subholding_of"].str.upper(), detail]
    ordered = df.sort_values(["_home_filed", "_home_doc", "trade_id"]).index
    same = [s.loc[ordered] for s in same]
    nth = df.loc[ordered].groupby([*same, df.loc[ordered, "_home_doc"]]).cumcount()
    first = df.loc[ordered, "trade_id"].groupby([*same, nth]).transform("first")
    # Two copies printed in the same report are never a double report, whatever one of them corrects.
    own_doc = df.loc[ordered, "doc_id"]
    return first[(first != df.loc[ordered, "trade_id"]) & (first.str.split("-").str[0] != own_doc)]


def repeats_in_report(df: pd.DataFrame) -> pd.Series:
    """Flag second and later copies of a trade inside one report (the first copy is not flagged)."""
    basic = ["doc_id", "asset", "transaction_type", "trade_date", "amount_raw", "owner"]
    full = basic + ["subholding_of", "description", "location", "comments", "notification_date"]
    flag = pd.Series("", index=df.index)
    flag[df.duplicated(basic)] = "differs in account or notes"
    flag[df.duplicated(full)] = "identical"
    return flag


def fill_tickers(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Fill missing tickers where the text is clear. Returns (ticker, ticker_source)."""
    ticker, source = df["ticker"].copy(), df["ticker"].map(lambda t: "report" if t else "")
    notes_ok = pd.Series([not (is_debt(a, n) or k or CRYPTO.search(f"{a} {n}".upper()))
                for a, n, k in zip(df["asset"], df["_notes"], df["_kind"])], index=df.index)
    open_rows = df[(df["ticker"] == "") & df["asset_code"].isin({"", "OT"}) & notes_ok]
    known = df[(df["ticker"] != "") & df["asset_code"].isin(STOCK_CODES)]
    names = known["ticker"].groupby(known["asset"].map(simple_name)).agg(["nunique", "size", "first"])
    # One ticker only, seen at least twice: a single sighting could be the member's own typo.
    names = names[(names["nunique"] == 1) & (names["size"] >= 2) & (names.index != "")]["first"]
    all_known = set(known["ticker"])
    for i, asset in open_rows["asset"].items():
        text = asset.upper().strip()
        printed = re.search(r"(?:^| - )([A-Z]{2,5})(?: ETF)? \[OT\]$", text)
        if printed and (printed[1] in all_known or "ETF - " in text):
            ticker[i], source[i] = printed[1], "asset text"
        elif simple_name(asset) in names.index:
            ticker[i], source[i] = names[simple_name(asset)], "same asset name"
    return ticker, source


def stock_note(row: pd.Series) -> str:
    """Why a row can't go in the stock tests, or '' if it can."""
    # The form's own code comes first: a bond that can be "called" early is still a bond.
    if row["asset_code"] not in STOCK_CODES:
        return CODE_NOTES.get(row["asset_code"], "other asset type")
    if row["_kind"]:
        return row["_kind"]
    if CRYPTO.search(f"{row['asset']} {row['_notes']}".upper()):
        return "crypto"
    if is_debt(row["asset"], row["_notes"]):
        return "bond"
    if not row["ticker"]:
        return "no ticker"
    if re.search(r"\bWARRANTS?\b", row["asset"].upper()) and not re.search(r"\bUNITS?\b", row["asset"].upper()):
        return "warrant"
    if row["transaction_type"] == "exchange":
        return "exchange, not a buy or sell"
    if "after the filing date" in row["problem"]:
        return "impossible trade date"
    return ""


def clean(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Run every step. Returns (clean trades, log rows with item, status and reason)."""
    df = prepare(raw)
    log: list[tuple[str, str, str]] = []
    links = link_corrections(df)
    df["replaces_trade_id"] = ""
    df["correction_match"] = ""
    drop: set[int] = set()
    for i, link in links.iterrows():
        deleted = df.at[i, "_status"] == "Deleted"
        if link["original"] == -1:
            if not deleted:
                df.at[i, "correction_match"] = "not found"
            log.append((df.at[i, "trade_id"], "skipped" if deleted else "kept",
                        f"{'deletion' if deleted else 'amendment'} with no safe match to an earlier trade"))
        else:
            original = df.at[link["original"], "trade_id"]
            df.loc[i, ["replaces_trade_id", "correction_match"]] = [original, link["match"]]
            for column in ["_home_doc", "_home_filed"]:
                df.at[i, column] = df.at[link["original"], column]
            drop.add(link["original"])
            log.append((original, "skipped",
                        f"{'deleted' if deleted else 'replaced'} by {df.at[i, 'trade_id']} ({link['match']})"))
        if deleted:
            drop.add(i)
            if link["original"] != -1:
                log.append((df.at[i, "trade_id"], "skipped", "deletion notice, not a trade"))
    df = df.drop(index=drop)

    doubles = double_reports(df)
    log += [(df.at[i, "trade_id"], "skipped", f"already reported as {first}") for i, first in doubles.items()]
    df = df.drop(index=doubles.index)

    df["repeat_in_report"] = repeats_in_report(df)
    df["ticker"], df["ticker_source"] = fill_tickers(df)
    df["stock_test_note"] = df.apply(stock_note, axis=1)
    df["stock_test"] = df["stock_test_note"] == ""
    # A correction that was itself corrected later is logged twice; the last entry is what happened to it.
    log_rows = pd.DataFrame(log, columns=["item", "status", "reason"]).drop_duplicates("item", keep="last")
    return df[[*raw.columns, *NEW_COLUMNS]], log_rows


def main() -> int:
    """Clean the trades, save the table and log, print the checks. Returns 1 if a check failed."""
    raw = pd.read_csv(TRADES_PATH, dtype=str, keep_default_na=False)
    trades, log = clean(raw)
    trades.to_csv(CLEAN_PATH, index=False)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / f"{LOG_NAME}.csv").write_text(",".join(LOG_COLUMNS) + "\n", encoding="utf-8")
    for row in log.itertuples():
        log_issue(LOG_NAME, "clean_trades", row.item, row.status, row.reason)

    gone = set(raw["trade_id"]) - set(trades["trade_id"])
    logged = set(log.loc[log["status"] == "skipped", "item"])
    ok = gone == logged and trades["trade_id"].is_unique
    print(f"{relative_to_root(CLEAN_PATH)}: {len(trades):,} rows x {trades.shape[1]} columns "
          f"({len(raw):,} raw rows, {len(gone):,} removed)")
    print(f"Every removed row has a logged reason: {'yes' if ok else 'NO'}")
    reasons = log["reason"].str.replace(r"\d{8}-\d+", "<id>", regex=True)
    print("\nLog:\n" + (log["status"] + ": " + reasons).value_counts().to_string())
    print("\nRepeats kept inside a report:\n" + trades["repeat_in_report"].value_counts().to_string())
    print("\nTicker source:\n" + trades["ticker_source"].value_counts().to_string())
    print("\nWhy rows are left out of the stock tests ('' = included):\n"
          + trades["stock_test_note"].value_counts().to_string())
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
