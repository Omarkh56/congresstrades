"""Turn one e-filed House PTR PDF into a list of trades.

How it works: every column of the trades table starts at a fixed horizontal
position, which we read from the table's own header row. Each word on the page
is then put in a column by where it sits, not by its order in the text. That
keeps wrapped cells together: "$15,001 -" on one line and "$50,000" on the next
are both in the Amount column, so they join into one amount.

Reading down the page, a line is one of:
  a header line           sets the column positions (repeated on every page)
  the start of a trade    has a transaction type and two dates in their columns
  a detail line           "Filing Status: New", "Subholding Of: ...", "Description: ..."
  a wrapped line          belongs to whatever came just before it
  the end of the table    the "* For the complete list" note, or the next section's heading

Nothing is dropped here: every asset type, amended row and odd date is kept.
Choosing which trades to analyse is a later step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pdfplumber

COLUMNS = ["id", "owner", "asset", "type", "date", "notified", "amount", "cap_gains"]
# First word of each header cell, lower-cased, and the column it marks.
HEADER_WORDS = {"id": "id", "owner": "owner", "asset": "asset", "transaction": "type", "date": "date",
                "notification": "notified", "amount": "amount", "cap.": "cap_gains"}
SECTION_HEADING_SIZE = 11.5   # section headings are 12pt or larger; table text is under 10pt
LINE_TOLERANCE = 3.0          # words whose bottoms are this close (in points) are on the same line
COLUMN_TOLERANCE = 3.0        # a word may start this far left of its column's header

_DATE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
_TYPE = re.compile(r"^[PSE]$", re.IGNORECASE)
_ASSET_CODE = re.compile(r"\[\s*([A-Za-z0-9]{2})\s*\]")
_PARENTHESES = re.compile(r"\(([^()]*)\)")
_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,5}([.\-/$][A-Z0-9]{1,3})?$")
_TICKER_PREFIX = re.compile(r"^[A-Z]+\s*:\s*")   # "NASDAQ: DESY", "Symbol: CWGIX"
_MONEY = re.compile(r"\$\s*([\d,]*\.?\d+)")

# Detail labels are printed in small capitals. Files up to about 2025 give the
# letters in a jumble of cases with stray gaps ("F ILINg S TaTUS:"); newer files
# lose all but the initials and pad with NUL characters ("F\0\0\0\0\0 S\0\0\0\0\0:").
_DETAIL_LABELS = {
    "filing_status": (r"F\s*ILING\s*S\s*TATUS\s*:", r"F\0+\s*S\0+\s*:"),
    "subholding_of": (r"S\s*UBHOLDING\s*O\s*F\s*:", r"S\0+\s*O\0+\s*:"),
    "description": (r"D\s*ESCRIPTION\s*:", r"D\0+\s*:"),
    "location": (r"L\s*OCATION\s*:", r"L\0+\s*:"),
    "comments": (r"C\s*OMMENTS?\s*:", r"C\0+\s*:"),
}
_DETAIL_PATTERNS = {name: re.compile(f"^(?:{'|'.join(patterns)})", re.IGNORECASE)
                    for name, patterns in _DETAIL_LABELS.items()}

TRADE_FIELDS = ["original_id", "owner", "asset", "ticker", "asset_code", "transaction_type",
                "trade_date", "notification_date", "amount_low", "amount_high", "filing_status",
                "subholding_of", "description", "location", "comments",
                "type_raw", "trade_date_raw", "notification_date_raw", "amount_raw", "page"]


@dataclass
class ParsedPtr:
    """What came out of one PDF. date_pairs is a second, separate count of trades (see count_date_pairs)."""

    pages: int = 0
    text_chars: int = 0
    date_pairs: int = 0
    trades: list[dict[str, object]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def group_into_lines(words: list[dict]) -> list[list[dict]]:
    """Group a page's words into lines, top to bottom, each sorted left to right.

    Uses the bottom of each word: small capitals and full capitals on one line
    have different tops but share a baseline.
    """
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda w: w["bottom"]):
        if lines and word["bottom"] - lines[-1][0]["bottom"] <= LINE_TOLERANCE:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def header_columns(line: list[dict]) -> dict[str, float] | None:
    """If this line is the table's header row, return each column's left edge; otherwise None."""
    found: dict[str, float] = {}
    for word in line:
        column = HEADER_WORDS.get(clean(word["text"]).lower())
        if column and column not in found:
            found[column] = word["x0"]
    needed = set(COLUMNS) - {"cap_gains"}   # the oldest forms have no capital-gains column
    return found if needed <= set(found) else None


def split_into_cells(line: list[dict], columns: dict[str, float]) -> dict[str, str]:
    """Put each word in the right-most column that starts at or before it; return text per column."""
    cells: dict[str, list[str]] = {name: [] for name in COLUMNS}
    edges = sorted(columns.items(), key=lambda item: item[1])
    for word in line:
        name = edges[0][0]
        for column, left in edges:
            if word["x0"] >= left - COLUMN_TOLERANCE:
                name = column
        cells[name].append(word["text"])
    return {name: clean(" ".join(texts)) for name, texts in cells.items()}


def clean(text: str) -> str:
    """Remove NUL padding characters and collapse runs of spaces."""
    return " ".join(text.replace("\0", "").split())


def starts_trade(cells: dict[str, str]) -> bool:
    """A new trade has a type (P, S or E) and a date in both date columns."""
    first_word = cells["type"].split(" ")[0]
    return bool(_TYPE.match(first_word) and _DATE.match(cells["date"]) and _DATE.match(cells["notified"]))


def detail_label(line_text: str) -> tuple[str, str] | None:
    """If the line starts with a detail label, return (field name, text after the label)."""
    for name, pattern in _DETAIL_PATTERNS.items():
        match = pattern.match(line_text)
        if match:
            return name, clean(line_text[match.end():])
    return None


def iso_date(text: str) -> str:
    """'7/6/2016' -> '2016-07-06'. Returns '' if it is not a real calendar date."""
    try:
        return datetime.strptime(text, "%m/%d/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return ""


def transaction_type(text: str) -> str:
    """'P' -> purchase, 'S' -> sale, 'S (partial)' -> partial_sale, 'E' -> exchange, else ''."""
    compact = text.lower().replace(" ", "")
    return {"p": "purchase", "s": "sale", "s(partial)": "partial_sale", "e": "exchange"}.get(compact, "")


def amount_band(text: str) -> tuple[float | None, float | None]:
    """'$1,001 - $15,000' -> (1001, 15000). 'Over $50,000,000' -> (50000000, None). Unreadable -> (None, None)."""
    values = [float(v.replace(",", "")) for v in _MONEY.findall(text)]
    if len(values) == 2:
        return values[0], values[1]
    if len(values) == 1:
        return values[0], None if "over" in text.lower() else values[0]
    return None, None


def ticker_and_code(asset: str) -> tuple[str, str]:
    """Pull the ticker and asset-type code out of 'Albemarle Corporation (AlB) [ST]' -> ('ALB', 'ST').

    The ticker is the last bracketed word before the code that looks like one.
    The PDF font mixes up letter case, so both are upper-cased.
    """
    codes = list(_ASSET_CODE.finditer(asset))
    code = codes[-1].group(1).upper() if codes else ""
    before_code = asset[:codes[-1].start()] if codes else asset
    candidates = [_TICKER_PREFIX.sub("", text.strip().upper()) for text in _PARENTHESES.findall(before_code)]
    tickers = [text for text in candidates if _TICKER.match(text)]
    return (tickers[-1] if tickers else ""), code


def _finish(raw: dict[str, list[str]], page: int) -> dict[str, object]:
    """Join a trade's collected pieces and clean the values."""
    text = {name: clean(" ".join(parts)) for name, parts in raw.items()}
    ticker, code = ticker_and_code(text["asset"])
    low, high = amount_band(text["amount"])
    return {
        "original_id": text["id"], "owner": text["owner"].upper() or "SELF", "asset": text["asset"],
        "ticker": ticker, "asset_code": code, "transaction_type": transaction_type(text["type"]),
        "trade_date": iso_date(text["date"]), "notification_date": iso_date(text["notified"]),
        "amount_low": low, "amount_high": high,
        **{name: text[name] for name in _DETAIL_LABELS},
        "type_raw": text["type"], "trade_date_raw": text["date"],
        "notification_date_raw": text["notified"], "amount_raw": text["amount"], "page": page,
    }


def trade_problems(trade: dict[str, object]) -> list[str]:
    """Names of required values that are missing or unreadable in one trade."""
    required = ["asset", "transaction_type", "trade_date", "notification_date", "amount_low", "filing_status"]
    return [name for name in required if trade[name] in ("", None)]


def count_date_pairs(text: str) -> int:
    """Count trades a second way: 'type date date' in the plain text, ignoring column positions."""
    return len(re.findall(r"\b[PSE](?: \(partial\))? \d{1,2}/\d{1,2}/\d{4} \d{1,2}/\d{1,2}/\d{4}", text,
                          re.IGNORECASE))


def parse_ptr(pdf_path: Path) -> ParsedPtr:
    """Read one PTR PDF. A scan comes back with text_chars == 0 and no trades."""
    result = ParsedPtr()
    columns: dict[str, float] | None = None
    raw: dict[str, list[str]] | None = None   # the trade being read
    raw_page = 0
    detail: str | None = None                 # the detail field being read, if any
    table_ended = False

    with pdfplumber.open(pdf_path) as pdf:
        result.pages = len(pdf.pages)
        for page_number, page in enumerate(pdf.pages, start=1):
            result.text_chars += len(page.chars)
            if not page.chars:
                continue
            in_header = False
            for line in group_into_lines(page.extract_words(extra_attrs=["fontname", "size"])):
                line_text = " ".join(word["text"] for word in line)
                result.date_pairs += count_date_pairs(line_text)
                found = header_columns(line)
                if found:
                    columns, in_header, table_ended = found, True, False
                    continue
                if columns is None or table_ended:
                    continue
                bold = all("Bold" in word["fontname"] for word in line)
                if in_header and bold and line[0]["size"] < SECTION_HEADING_SIZE:
                    continue   # rest of the header: "Type / Date / Gains > / $200?"
                in_header = False
                if line_text.startswith("* For the complete") or line[0]["size"] >= SECTION_HEADING_SIZE:
                    table_ended = True
                    continue
                cells = split_into_cells(line, columns)
                if starts_trade(cells):
                    if raw is not None:
                        result.trades.append(_finish(raw, raw_page))
                    raw = {name: [] for name in [*COLUMNS, *_DETAIL_LABELS]}
                    raw_page, detail = page_number, None
                elif raw is None:
                    result.problems.append(f"page {page_number}: text before the first trade: {clean(line_text)!r}")
                    continue
                else:
                    label = detail_label(line_text)
                    if label:
                        detail, rest = label
                        raw[detail].append(rest)
                        continue
                    if detail:   # details run across the full page width
                        raw[detail].append(line_text)
                        continue
                for name, text in cells.items():
                    if text:
                        raw[name].append(text)
    if raw is not None:
        result.trades.append(_finish(raw, raw_page))
    return result
