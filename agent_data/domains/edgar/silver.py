# Silver: parses each Bronze filing into ordered elements (headings, paragraphs, Markdown tables), labels every
# element with its 10-K item, and either accepts the filing or quarantines it with a reason. Takes in
# bronze/filings_raw plus the raw files; gives back two Delta tables and a summary.
#   silver/filings          one row per Bronze filing: status "parsed" or "quarantined" (+ reason), sections found
#   silver/filing_elements  one row per element of every PARSED filing (quarantined filings get none)
# A filing is parsed again only when its bytes (content_sha256) or the parser/version change, so reruns are cheap.
# Write order per batch — elements first, then the filings rows — so a crash just means those filings are
# parsed again next run; elements are swapped per filing in one commit, so no stale or duplicate rows remain.

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from agent_data.domains.edgar.bronze import FILINGS_RAW_TABLE
from agent_data.domains.edgar.sections import ITEM_TITLES, REQUIRED_ITEMS, SectionMap, find_sections
from agent_data.engine._shared.errors import LakeError, ParseError
from agent_data.engine._shared.logging import get_logger, log_event
from agent_data.engine.lake.base import LakeStore
from agent_data.engine.parse.base import ParsedDocument, Parser, is_html, is_markdown_table

_log = get_logger(__name__)

FILINGS_TABLE = "silver/filings"
ELEMENTS_TABLE = "silver/filing_elements"
DEFAULT_BATCH_SIZE = 10   # filings per commit: bounds memory and keeps the number of small Delta files low

# Which filing this is, copied from Bronze so Silver can be read without a join.
_FILING_COLUMNS = {
    "accession": "string", "cik": "string", "ticker": "string", "form": "string", "is_amendment": "bool",
    "fiscal_year": "int32", "report_date": "date", "filing_date": "date", "source_url": "string",
    "object_path": "string", "content_sha256": "string",
}
# One row per Bronze filing: the outcome, how it was parsed, and what was found.
FILINGS_SCHEMA = {
    **_FILING_COLUMNS, "status": "string", "quarantine_reason": "string", "quarantine_detail": "string",
    "parser": "string", "parser_version": "string", "sections_found": "string",
    "sections_from_running_headers": "string", "has_item_1a": "bool", "has_item_7": "bool",
    "element_count": "int32", "table_count": "int32", "char_count": "int64", "parsed_at": "timestamp",
    "run_id": "string",
}
# One row per element of a parsed filing, in reading order (seq); tables hold Markdown in `text`.
ELEMENTS_SCHEMA = {
    "element_id": "string", "accession": "string", "cik": "string", "ticker": "string", "fiscal_year": "int32",
    "seq": "int32", "section_code": "string", "section_title": "string", "kind": "string", "text": "string",
    "char_count": "int32", "parser": "string", "parser_version": "string", "run_id": "string",
}

# Why a filing can be quarantined (kept out of Silver elements, raw file untouched in Bronze).
QUARANTINE_REASONS = ("hash_mismatch", "unsupported_content_type", "parse_failed", "empty_document",
                      "missing_item_1a", "missing_item_7", "missing_items_1a_7")


@dataclass
class SilverSummary:
    """What one Silver run did; printed as JSON by the runner and returned to the Airflow task."""

    run_id: str
    parser: str
    parser_version: str
    bronze_filings: int = 0
    up_to_date: int = 0
    parsed: int = 0
    quarantined: int = 0
    quarantine_reasons: dict[str, int] = field(default_factory=dict)
    elements_written: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)


@dataclass
class _Outcome:
    """One filing's result: its silver/filings row and (when parsed) its element rows."""

    filing_row: dict[str, Any]
    element_rows: list[dict[str, Any]]


def element_id(accession: str, seq: int) -> str:
    # A stable id per element position in a filing; the same filing and position always get the same id.
    return hashlib.sha256(f"{accession}|{seq}".encode()).hexdigest()[:32]


def filings_to_parse(lake: LakeStore, parser: Parser, accessions: Sequence[str] | None = None,
                     reparse: bool = False) -> tuple[list[dict[str, Any]], int, int]:
    # The Bronze rows that need (re-)parsing: new filings, changed bytes, or a different parser/version.
    # Returns (rows to parse, Bronze filings considered, how many were already up to date).
    bronze = lake.read_rows(FILINGS_RAW_TABLE)
    if accessions:
        wanted = set(accessions)
        bronze = [row for row in bronze if row["accession"] in wanted]
    done = {r["accession"]: r for r in lake.read_rows(
        FILINGS_TABLE, columns=["accession", "content_sha256", "parser", "parser_version"])}
    fingerprint = (parser.name, parser.version)
    todo = [row for row in bronze if reparse or _is_stale(row, done.get(row["accession"]), fingerprint)]
    todo.sort(key=lambda r: (r["ticker"], r["fiscal_year"], r["accession"]))
    return todo, len(bronze), len(bronze) - len(todo)


def _is_stale(bronze_row: dict[str, Any], silver_row: dict[str, Any] | None, fingerprint: tuple[str, str]) -> bool:
    # True when there's no Silver row yet, or it was made from other bytes or by another parser/version.
    if silver_row is None:
        return True
    return (silver_row["content_sha256"] != bronze_row["content_sha256"]
            or (silver_row["parser"], silver_row["parser_version"]) != fingerprint)


def build_silver(lake: LakeStore, parser: Parser, run_id: str, accessions: Sequence[str] | None = None,
                 reparse: bool = False, batch_size: int = DEFAULT_BATCH_SIZE,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> SilverSummary:
    # The whole Silver step: find what needs parsing, then parse and commit it in small batches.
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    summary = SilverSummary(run_id=run_id, parser=parser.name, parser_version=parser.version)
    todo, summary.bronze_filings, summary.up_to_date = filings_to_parse(lake, parser, accessions, reparse)
    for start in range(0, len(todo), batch_size):
        _commit_batch(lake, parser, todo[start:start + batch_size], run_id, now, summary)
    summary.quarantine_reasons = dict(sorted(summary.quarantine_reasons.items()))
    return summary


def _commit_batch(lake: LakeStore, parser: Parser, batch: list[dict[str, Any]], run_id: str,
                  now: Callable[[], datetime], summary: SilverSummary) -> None:
    # Parse a batch, then commit: elements first (swapped per filing), the filings rows last ("done" marker).
    outcomes = []
    for row in batch:
        try:
            outcomes.append(parse_filing(lake, parser, row, run_id, now()))
        except LakeError as exc:   # the raw file couldn't be read: a Bronze problem, retried next run
            summary.failures.append({"ticker": row["ticker"], "accession": row["accession"], "stage": "read",
                                     "error": str(exc)})
            log_event(_log, "silver_read_failed", ticker=row["ticker"], accession=row["accession"])
    if not outcomes:
        return
    elements = [e for o in outcomes for e in o.element_rows]
    lake.replace_rows(ELEMENTS_TABLE, elements, ELEMENTS_SCHEMA, "accession",
                      [o.filing_row["accession"] for o in outcomes])
    lake.upsert_rows(FILINGS_TABLE, [o.filing_row for o in outcomes], FILINGS_SCHEMA, key="accession")
    _tally(outcomes, summary)


def _tally(outcomes: list[_Outcome], summary: SilverSummary) -> None:
    # Add a committed batch's outcomes to the run summary and log each filing's result.
    for o in outcomes:
        row = o.filing_row
        summary.elements_written += len(o.element_rows)
        if row["status"] == "parsed":
            summary.parsed += 1
        else:
            summary.quarantined += 1
            reason = row["quarantine_reason"]
            summary.quarantine_reasons[reason] = summary.quarantine_reasons.get(reason, 0) + 1
        log_event(_log, "silver_filing", ticker=row["ticker"], accession=row["accession"], status=row["status"],
                  reason=row["quarantine_reason"], elements=len(o.element_rows))


def parse_filing(lake: LakeStore, parser: Parser, bronze_row: dict[str, Any], run_id: str,
                 at: datetime) -> _Outcome:
    # Read one raw filing, check its fingerprint, parse it, find its items, and decide: parsed or quarantined.
    base = {name: bronze_row.get(name) for name in _FILING_COLUMNS}
    stamp = {"parser": parser.name, "parser_version": parser.version, "parsed_at": at, "run_id": run_id}
    content = lake.get_object(bronze_row["object_path"])
    if hashlib.sha256(content).hexdigest() != bronze_row["content_sha256"]:
        return _quarantine(base, stamp, "hash_mismatch", "stored bytes don't match Bronze's content_sha256")
    if not is_html(bronze_row.get("content_type")):
        return _quarantine(base, stamp, "unsupported_content_type", f"content type {bronze_row.get('content_type')!r}")
    try:
        parsed = parser.parse(content, bronze_row["content_type"])
    except ParseError as exc:
        return _quarantine(base, stamp, "parse_failed", str(exc)[:500])
    if not parsed.elements:
        return _quarantine(base, stamp, "empty_document", "the parser found no text")
    sections = find_sections(parsed.elements, parsed.running_headers)
    reason = _missing_reason(sections.missing_required())
    if reason:
        return _quarantine(base, stamp, reason, "not found with a real body: " + ", ".join(
            f"Item {c}" for c in sections.missing_required()), parsed, sections)
    row = {**base, **stamp, **_parse_stats(parsed, sections), "status": "parsed", "quarantine_reason": None,
           "quarantine_detail": None}
    return _Outcome(row, _element_rows(base, stamp, parsed, sections))


def _missing_reason(missing: Sequence[str]) -> str | None:
    # The quarantine reason naming which required items are missing, or None when both were found.
    if not missing:
        return None
    return "missing_items_1a_7" if len(missing) == len(REQUIRED_ITEMS) else f"missing_item_{missing[0].lower()}"


def _quarantine(base: dict[str, Any], stamp: dict[str, Any], reason: str, detail: str,
                parsed: ParsedDocument | None = None, sections: SectionMap | None = None) -> _Outcome:
    # A quarantined filing: a filings row with the reason (and parse stats when it did parse), no elements.
    log_event(_log, "silver_quarantine", accession=base["accession"], reason=reason)
    stats = _parse_stats(parsed, sections) if parsed and sections else _empty_stats()
    return _Outcome({**base, **stamp, **stats, "status": "quarantined", "quarantine_reason": reason,
                     "quarantine_detail": detail}, [])


def _parse_stats(parsed: ParsedDocument, sections: SectionMap) -> dict[str, Any]:
    # The per-filing numbers stored in silver/filings: what was found and how big it is.
    from_headers = [c for c in sections.codes_in_order() if sections.sections[c].method == "running_header"]
    return {"sections_found": ",".join(sections.codes_in_order()) or None,
            "sections_from_running_headers": ",".join(from_headers) or None,
            "has_item_1a": sections.found("1A"), "has_item_7": sections.found("7"),
            "element_count": len(parsed.elements), "table_count": parsed.table_count,
            "char_count": parsed.char_count}


def _empty_stats() -> dict[str, Any]:
    # Stats for a filing that never got as far as parsing.
    return {"sections_found": None, "sections_from_running_headers": None, "has_item_1a": False,
            "has_item_7": False, "element_count": 0, "table_count": 0, "char_count": 0}


def _element_rows(base: dict[str, Any], stamp: dict[str, Any], parsed: ParsedDocument,
                  sections: SectionMap) -> list[dict[str, Any]]:
    # One silver/filing_elements row per element, labelled with its item code and the item's official name.
    rows = []
    for element, code in zip(parsed.elements, sections.labels, strict=True):
        rows.append({"element_id": element_id(base["accession"], element.seq), "accession": base["accession"],
                     "cik": base["cik"], "ticker": base["ticker"], "fiscal_year": base["fiscal_year"],
                     "seq": element.seq, "section_code": code, "section_title": ITEM_TITLES.get(code or ""),
                     "kind": element.kind, "text": element.text, "char_count": len(element.text),
                     "parser": stamp["parser"], "parser_version": stamp["parser_version"],
                     "run_id": stamp["run_id"]})
    return rows


def verify_silver(lake: LakeStore) -> dict[str, Any]:
    # Check the Silver promises: every Bronze filing has a current Silver row; every parsed filing has Items 1A
    # and 7 and exactly its element rows; every quarantined filing has a reason and no elements; every table
    # element is Markdown.
    bronze = {r["accession"]: r["content_sha256"] for r in lake.read_rows(
        FILINGS_RAW_TABLE, columns=["accession", "content_sha256"])}
    filings = lake.read_rows(FILINGS_TABLE)
    elements = lake.read_rows(ELEMENTS_TABLE, columns=["accession", "kind", "text"])
    problems = _coverage_problems(bronze, filings) + [p for f in filings for p in _filing_problems(f)]
    problems += _element_problems(filings, elements)
    statuses = Counter(f["status"] for f in filings)
    return {"ok": not problems, "bronze_filings": len(bronze), "silver_filings": len(filings),
            "parsed": statuses.get("parsed", 0), "quarantined": statuses.get("quarantined", 0),
            "elements": len(elements), "tables": sum(1 for e in elements if e["kind"] == "table"),
            "problem_count": len(problems), "problems": problems[:20]}


def _coverage_problems(bronze: dict[str, str], filings: Iterable[dict[str, Any]]) -> list[str]:
    # Every Bronze filing needs a Silver row made from the same bytes; Silver rows need a Bronze filing.
    silver = {f["accession"]: f["content_sha256"] for f in filings}
    problems = [f"not parsed yet: {a}" for a in sorted(set(bronze) - set(silver))]
    problems += [f"in Silver but not in Bronze: {a}" for a in sorted(set(silver) - set(bronze))]
    problems += [f"parsed from older bytes: {a}" for a in sorted(set(bronze) & set(silver)) if bronze[a] != silver[a]]
    return problems


def _filing_problems(f: dict[str, Any]) -> list[str]:
    # A parsed filing must have both required items; a quarantined one must say why.
    if f["status"] == "parsed" and not (f["has_item_1a"] and f["has_item_7"]):
        return [f"parsed without Item 1A and Item 7: {f['accession']}"]
    if f["status"] == "quarantined" and f["quarantine_reason"] not in QUARANTINE_REASONS:
        return [f"quarantined without a known reason: {f['accession']}"]
    if f["status"] not in ("parsed", "quarantined"):
        return [f"unknown status {f['status']!r}: {f['accession']}"]
    return []


def _element_problems(filings: list[dict[str, Any]], elements: list[dict[str, Any]]) -> list[str]:
    # Element counts must match each filing's row (zero for quarantined); every table must be Markdown.
    counts = Counter(e["accession"] for e in elements)
    expected = {f["accession"]: (f["element_count"] if f["status"] == "parsed" else 0) for f in filings}
    problems = [f"element rows ({counts.get(a, 0)}) != expected ({n}): {a}" for a, n in sorted(expected.items())
                if counts.get(a, 0) != n]
    problems += [f"elements without a filings row: {a}" for a in sorted(set(counts) - set(expected))]
    bad_tables = Counter(e["accession"] for e in elements if e["kind"] == "table" and not is_markdown_table(e["text"]))
    problems += [f"{n} table(s) not stored as Markdown: {a}" for a, n in sorted(bad_tables.items())]
    return problems
