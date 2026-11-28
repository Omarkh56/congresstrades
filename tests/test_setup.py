"""Offline tests for the download and parsing helpers (no network needed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import config
from src.fetch import download_file
from src.house_index import load_index, ptr_filings
from src.ptr_pdf import ptr_pdf_url

SAMPLE_XML = """<?xml version="1.0" encoding="utf-8"?>
<FinancialDisclosure>
  <Member><Prefix>Hon.</Prefix><Last>Doe</Last><First>Jane</First><Suffix />
    <FilingType>P</FilingType><StateDst>CA01</StateDst><Year>2024</Year>
    <FilingDate>1/2/2024</FilingDate><DocID>20000001</DocID></Member>
  <Member><Prefix /><Last>Roe</Last><First>Rick</First><Suffix />
    <FilingType>C</FilingType><StateDst>TX02</StateDst><Year>2024</Year>
    <FilingDate>3/4/2024</FilingDate><DocID>10000002</DocID></Member>
</FinancialDisclosure>
"""


class FakeResponse:
    def __init__(self, content: bytes, content_type: str) -> None:
        self.content = content
        self.headers = {"Content-Type": content_type}


class FakeSession:
    """Stands in for PoliteSession; records whether a request was made."""

    def __init__(self, response: FakeResponse | None = None) -> None:
        self.response = response
        self.calls = 0

    def get(self, url: str) -> FakeResponse:
        self.calls += 1
        assert self.response is not None
        return self.response


@pytest.fixture(autouse=True)
def temp_log_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Send logs to a temp folder so tests never touch data/processed/logs."""
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(config, "LOG_DIR", log_dir)
    return log_dir


def test_load_index_keeps_every_field(tmp_path: Path) -> None:
    xml_path = tmp_path / "sample.xml"
    xml_path.write_text(SAMPLE_XML, encoding="utf-8")
    df = load_index(xml_path)
    assert list(df.columns) == ["Prefix", "Last", "First", "Suffix", "FilingType",
                                "StateDst", "Year", "FilingDate", "DocID"]
    assert df.loc[1, "Prefix"] == ""  # empty tag -> empty string
    assert ptr_filings(df)["DocID"].tolist() == ["20000001"]


def test_ptr_pdf_url_builds_and_rejects_bad_ids() -> None:
    assert ptr_pdf_url(2024, "20024277").endswith("/ptr-pdfs/2024/20024277.pdf")
    with pytest.raises(ValueError):
        ptr_pdf_url(2024, "../../etc")


def test_download_skips_cached_file_without_a_request(tmp_path: Path, temp_log_dir: Path) -> None:
    dest = tmp_path / "already.pdf"
    dest.write_bytes(b"%PDF-1.7 cached")
    session = FakeSession()
    assert download_file("https://example.org/a.pdf", dest, session) == dest
    assert session.calls == 0
    assert "skipped" in (temp_log_dir / "downloads.csv").read_text()


def test_download_refuses_unexpected_content(tmp_path: Path, temp_log_dir: Path) -> None:
    dest = tmp_path / "new.pdf"
    session = FakeSession(FakeResponse(b"<html>Access denied</html>", "text/html"))
    assert download_file("https://example.org/b.pdf", dest, session, expected_start=b"%PDF") is None
    assert not dest.exists() and not dest.with_name("new.pdf.part").exists()
    assert "failed" in (temp_log_dir / "downloads.csv").read_text()
