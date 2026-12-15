# Tests for the Docling adapter. Docling is an optional extra kept out of the dev environment, so the real
# conversion test only runs where it's installed; without it the adapter must fail with an install hint.

from __future__ import annotations

import importlib.util

import pytest

from agent_data.engine._shared.errors import MissingExtraError, ParseError
from agent_data.engine.parse.base import Parser, is_markdown_table
from agent_data.engine.parse.docling import DoclingHtmlParser

_HAS_DOCLING = importlib.util.find_spec("docling") is not None


def test_it_satisfies_the_parser_interface_without_importing_docling():
    parser = DoclingHtmlParser()
    assert isinstance(parser, Parser)
    assert parser.name == parser.backend == "docling"
    assert parser.version.startswith("1+docling-")


def test_non_html_and_empty_input_are_rejected_before_docling_loads():
    with pytest.raises(ParseError, match="only reads HTML"):
        DoclingHtmlParser().parse(b"x", "application/pdf")
    with pytest.raises(ParseError, match="empty"):
        DoclingHtmlParser().parse(b"")


@pytest.mark.skipif(_HAS_DOCLING, reason="docling is installed here")
def test_missing_docling_extra_gives_an_install_hint():
    with pytest.raises(MissingExtraError, match=r"agent-data\[docling\]"):
        DoclingHtmlParser().parse(b"<html><body><p>x</p></body></html>")


@pytest.mark.skipif(not _HAS_DOCLING, reason="needs the docling extra")
def test_docling_parses_paragraphs_and_markdown_tables():
    html = (b"<html><body><h2>Item 1A. Risk Factors</h2><p>Our business is risky.</p>"
            b"<table><tr><td></td><td>2024</td></tr><tr><td>Sales</td><td>$</td><td>10</td></tr></table>"
            b"</body></html>")
    doc = DoclingHtmlParser().parse(html)
    assert any(e.text == "Our business is risky." for e in doc.elements)
    tables = [e for e in doc.elements if e.kind == "table"]
    assert tables and all(is_markdown_table(t.text) for t in tables)
