# Tests for the 10-K item finder: headings vs prose, TOC rows ignored, longest occurrence wins, labels per
# element, and the running-header fallback for reports that point to MD&A by page number.

from __future__ import annotations

import pytest

from agent_data.domains.edgar.__tests__.filings import annual_report_style, ten_k
from agent_data.domains.edgar.sections import ITEM_TITLES, find_sections, item_code
from agent_data.engine.parse.base import Element
from agent_data.engine.parse.html_bs4 import Bs4HtmlParser


def _el(text: str, kind: str = "paragraph", seq: int = 0) -> Element:
    return Element(seq=seq, kind=kind, text=text)  # type: ignore[arg-type]


@pytest.mark.parametrize("text, code", [
    ("Item 1A. Risk Factors", "1A"), ("ITEM 7 — Management’s Discussion", "7"), ("Item 1.Business.", "1"),
    ("item 7a: Market Risk", "7A"), ("Items 1 and 2. Business and Properties", "1"), ("Item 9C.", "9C"),
    ("Item 16. Form 10-K Summary", "16"),
])
def test_item_headings_are_recognised(text, code):
    assert item_code(_el(text)) == code


@pytest.mark.parametrize("text", [
    "Item 1A of this Form 10-K describes the risks.",      # prose that mentions an item
    "Item 2024. Not a real item",                          # not an item number
    "Item 17. Not a 10-K item",                            # outside the 10-K list
    "Item 1A. " + "x" * 300,                               # far too long to be a heading
    "Item 1.5 million units were sold",                    # a decimal number, not an item
])
def test_prose_and_non_items_are_not_headings(text):
    assert item_code(_el(text)) is None


def test_table_rows_are_never_headings():
    assert item_code(_el("| Item 1A. | Risk Factors |\n|---|---|", kind="table")) is None


def test_a_full_10k_finds_every_item_and_labels_elements():
    doc = Bs4HtmlParser().parse(ten_k())
    sections = find_sections(doc.elements, doc.running_headers)
    assert sections.codes_in_order() == ["1", "1A", "7", "8"]
    assert sections.missing_required() == []
    assert sections.labels[0] is None                        # the cover line comes before Item 1
    table_seq = next(e.seq for e in doc.elements if e.kind == "table" and "Revenue" in e.text)
    assert sections.labels[table_seq] == "8"                 # the table sits after Item 8's heading
    assert all(s.method == "item_header" for s in sections.sections.values())


def test_the_longest_occurrence_of_an_item_wins_over_a_short_cross_reference():
    body = "Real risk text. " * 100
    els = [_el("Item 1A. Risk Factors", seq=0), _el("see below", seq=1),
           _el("Item 1A. Risk Factors", seq=2), _el(body, seq=3), _el("Item 7. MD&A", seq=4), _el(body, seq=5)]
    sections = find_sections(els)
    assert sections.sections["1A"].start == 2
    assert sections.labels == [None, None, "1A", "1A", "7", "7"]


def test_a_short_required_item_is_reported_missing():
    els = [_el("Item 1A. Risk Factors", seq=0), _el("None.", seq=1), _el("Item 7. MD&A", seq=2),
           _el("x" * 2000, seq=3)]
    sections = find_sections(els)
    assert sections.missing_required() == ["1A"]
    assert not sections.found("1A") and sections.found("7")


def test_mdna_pointed_to_by_page_number_is_found_through_running_headers():
    doc = Bs4HtmlParser().parse(annual_report_style())
    sections = find_sections(doc.elements, doc.running_headers)
    assert sections.missing_required() == []
    mdna = sections.sections["7"]
    assert mdna.method == "running_header" and mdna.title == ITEM_TITLES["7"]
    labelled = [doc.elements[i].text for i, code in enumerate(sections.labels) if code == "7"]
    assert labelled and all("Note text" not in t for t in labelled)   # stops where the notes pages begin


def test_without_running_headers_a_page_pointer_stays_missing():
    doc = Bs4HtmlParser().parse(annual_report_style())
    assert find_sections(doc.elements).missing_required() == ["7"]


def test_an_empty_document_has_no_sections():
    sections = find_sections([])
    assert sections.labels == [] and sections.missing_required() == ["1A", "7"]
