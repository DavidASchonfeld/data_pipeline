# Tests for the Silver build on a real Delta lake in a temp folder: accepted and quarantined filings, the
# Markdown-table promise, rerun-does-nothing, re-parse on new bytes or a new parser, and verify_silver.

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import replace

import pytest

from agent_data.domains.edgar.__tests__.filings import annual_report_style, ten_k
from agent_data.domains.edgar.bronze import FILINGS_RAW_SCHEMA, FILINGS_RAW_TABLE
from agent_data.domains.edgar.silver import (
    ELEMENTS_TABLE,
    FILINGS_TABLE,
    build_silver,
    element_id,
    filings_to_parse,
    verify_silver,
)
from agent_data.engine._shared.errors import ParseError
from agent_data.engine.lake.delta_store import DeltaLakeStore
from agent_data.engine.parse.base import ParsedDocument, is_markdown_table
from agent_data.engine.parse.html_bs4 import Bs4HtmlParser

NOW = dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.timezone.utc)
# A Part III-only amendment: no Item 1A or Item 7, so it must be quarantined.
AMENDMENT = ten_k((("10", "Directors"), ("11", "Executive Compensation")))


@pytest.fixture
def lake(tmp_path) -> DeltaLakeStore:
    return DeltaLakeStore(str(tmp_path / "lake"))


def land(lake, accession: str, content: bytes, ticker: str = "AAPL", content_type: str = "text/html",
         sha: str | None = None) -> None:
    # Put a raw file plus its filings_raw row in Bronze, the way bronze.py does.
    path = f"bronze/raw/edgar/cik=1/accession={accession.replace('-', '')}/doc.htm"
    lake.put_object(path, content)
    row = {"accession": accession, "cik": "0000000001", "ticker": ticker, "form": "10-K", "is_amendment": False,
           "fiscal_year": 2024, "report_date": dt.date(2024, 9, 28), "filing_date": dt.date(2024, 11, 1),
           "source_url": "https://www.sec.gov/x", "primary_document": "doc.htm", "object_path": path,
           "sidecar_path": path + ".json", "content_sha256": sha or hashlib.sha256(content).hexdigest(),
           "bytes": len(content), "content_type": content_type, "fetched_at": NOW, "run_id": "bronze-run"}
    lake.upsert_rows(FILINGS_RAW_TABLE, [row], FILINGS_RAW_SCHEMA, key="accession")


def build(lake, parser=None, **kwargs):
    return build_silver(lake, parser or Bs4HtmlParser(), "run-1", now=lambda: NOW, **kwargs)


def filing(lake, accession):
    return next(r for r in lake.read_rows(FILINGS_TABLE) if r["accession"] == accession)


def test_a_complete_10k_is_parsed_with_labelled_elements_and_markdown_tables(lake):
    land(lake, "0001-24-000001", ten_k())
    summary = build(lake)
    assert (summary.parsed, summary.quarantined, summary.failures) == (1, 0, [])
    row = filing(lake, "0001-24-000001")
    assert row["status"] == "parsed" and row["has_item_1a"] and row["has_item_7"]
    assert row["sections_found"] == "1,1A,7,8" and row["sections_from_running_headers"] is None
    assert row["parser"] == "html_bs4" and row["parsed_at"] == NOW
    elements = sorted(lake.read_rows(ELEMENTS_TABLE), key=lambda e: e["seq"])
    assert len(elements) == row["element_count"] == summary.elements_written
    assert {e["section_code"] for e in elements} >= {"1", "1A", "7", "8"}
    tables = [e for e in elements if e["kind"] == "table"]
    assert len(tables) == row["table_count"] >= 1 and all(is_markdown_table(t["text"]) for t in tables)
    assert elements[0]["element_id"] == element_id("0001-24-000001", 0)
    assert verify_silver(lake)["ok"]


def test_annual_report_style_mdna_is_accepted_through_running_headers(lake):
    land(lake, "0001-24-000002", annual_report_style())
    build(lake)
    row = filing(lake, "0001-24-000002")
    assert row["status"] == "parsed" and row["sections_from_running_headers"] == "7"


@pytest.mark.parametrize("content, kwargs, reason", [
    (AMENDMENT, {}, "missing_items_1a_7"),
    (ten_k((("1", "Business"), ("1A", "Risk Factors"))), {}, "missing_item_7"),
    (ten_k((("1", "Business"), ("7", "MD&A"))), {}, "missing_item_1a"),
    (b"%PDF-1.7 binary", {"content_type": "application/pdf"}, "unsupported_content_type"),
    (ten_k(), {"sha": "0" * 64}, "hash_mismatch"),
    (b"<html><body><script>x</script></body></html>", {}, "empty_document"),
])
def test_filings_without_the_required_items_or_readable_bytes_are_quarantined(lake, content, kwargs, reason):
    land(lake, "0001-24-000003", content, **kwargs)
    summary = build(lake)
    row = filing(lake, "0001-24-000003")
    assert (row["status"], row["quarantine_reason"]) == ("quarantined", reason)
    assert row["quarantine_detail"]
    assert summary.quarantine_reasons == {reason: 1} and summary.elements_written == 0
    assert lake.read_rows(ELEMENTS_TABLE) == []
    assert verify_silver(lake)["ok"]   # a quarantined filing with a reason is a valid outcome


def test_a_parser_error_quarantines_the_filing_as_parse_failed(lake):
    class Broken(Bs4HtmlParser):
        def parse(self, content, content_type="text/html"):
            raise ParseError("bad markup")

    land(lake, "0001-24-000004", ten_k())
    build(lake, Broken())
    row = filing(lake, "0001-24-000004")
    assert row["quarantine_reason"] == "parse_failed" and "bad markup" in row["quarantine_detail"]


def test_a_rerun_parses_nothing(lake):
    land(lake, "0001-24-000005", ten_k())
    land(lake, "0001-24-000006", AMENDMENT, ticker="MSFT")
    first = build(lake)
    second = build(lake)
    assert (first.parsed, first.quarantined) == (1, 1)
    assert (second.parsed, second.quarantined, second.up_to_date) == (0, 0, 2)


def test_changed_bytes_or_a_new_parser_version_trigger_a_reparse_that_replaces_elements(lake):
    land(lake, "0001-24-000007", ten_k())
    build(lake)
    before = len(lake.read_rows(ELEMENTS_TABLE))
    land(lake, "0001-24-000007", ten_k((("1A", "Risk Factors"), ("7", "MD&A"))))   # SEC re-served new bytes
    assert build(lake).parsed == 1
    after = lake.read_rows(ELEMENTS_TABLE)
    assert 0 < len(after) < before and len({e["element_id"] for e in after}) == len(after)   # no stale rows

    class NewVersion(Bs4HtmlParser):
        version = "2"

    assert build(lake, NewVersion()).parsed == 1
    assert filing(lake, "0001-24-000007")["parser_version"] == "2"


def test_a_filing_that_becomes_quarantined_loses_its_old_elements(lake):
    land(lake, "0001-24-000008", ten_k())
    build(lake)
    land(lake, "0001-24-000008", AMENDMENT)
    build(lake)
    assert filing(lake, "0001-24-000008")["status"] == "quarantined"
    assert lake.read_rows(ELEMENTS_TABLE) == []


def test_reparse_and_accession_filters(lake):
    land(lake, "0001-24-000009", ten_k())
    land(lake, "0001-24-000010", ten_k(), ticker="MSFT")
    todo, considered, up_to_date = filings_to_parse(lake, Bs4HtmlParser(), accessions=["0001-24-000010"])
    assert ([r["accession"] for r in todo], considered, up_to_date) == (["0001-24-000010"], 1, 0)
    build(lake)
    assert build(lake, reparse=True).parsed == 2


def test_small_batches_commit_everything(lake):
    for n in range(5):
        land(lake, f"0001-24-00010{n}", ten_k(), ticker=f"T{n}")
    assert build(lake, batch_size=2).parsed == 5
    assert verify_silver(lake)["silver_filings"] == 5
    with pytest.raises(ValueError):
        build(lake, batch_size=0)


def test_an_unreadable_raw_file_is_a_failure_retried_next_run(lake):
    land(lake, "0001-24-000011", ten_k())
    lake.delete_object("bronze/raw/edgar/cik=1/accession=000124000011/doc.htm")
    summary = build(lake)
    assert summary.parsed == 0 and summary.failures[0]["stage"] == "read"
    assert lake.read_rows(FILINGS_TABLE) == []   # nothing recorded, so the next run tries again


def test_verify_reports_unparsed_stale_and_broken_rows(lake):
    land(lake, "0001-24-000012", ten_k())
    report = verify_silver(lake)
    assert not report["ok"] and report["problems"] == ["not parsed yet: 0001-24-000012"]
    build(lake)
    land(lake, "0001-24-000012", ten_k((("1A", "Risk Factors"), ("7", "MD&A"))))
    assert verify_silver(lake)["problems"] == ["parsed from older bytes: 0001-24-000012"]


def test_verify_catches_a_table_that_is_not_markdown(lake):
    class PlainTables(Bs4HtmlParser):
        def parse(self, content, content_type="text/html"):
            doc = super().parse(content, content_type)
            elements = tuple(replace(e, text="not markdown") if e.kind == "table" else e for e in doc.elements)
            return ParsedDocument(doc.parser, doc.parser_version, elements, doc.running_headers)

    land(lake, "0001-24-000013", ten_k())
    build(lake, PlainTables())
    report = verify_silver(lake)
    assert not report["ok"] and "not stored as Markdown" in report["problems"][0]
