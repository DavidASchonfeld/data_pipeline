# Tests for the BeautifulSoup HTML parser on small SEC-shaped documents: headings, hidden inline-XBRL,
# Markdown tables, layout tables, page furniture, and clear errors for content it can't read.

from __future__ import annotations

import pytest

from agent_data.engine._shared.errors import ParseError
from agent_data.engine.parse.base import Parser, is_markdown_table
from agent_data.engine.parse.html_bs4 import Bs4HtmlParser

BOLD = 'style="font-weight:700"'


def _parse(body: str):
    # Parse a body fragment wrapped like an iXBRL 10-K (XML declaration first, which bs4 would warn about).
    html = f'<?xml version="1.0"?><html><head><title>t</title><style>.x{{}}</style></head><body>{body}</body></html>'
    return Bs4HtmlParser().parse(html.encode())


def test_it_satisfies_the_parser_interface_and_names_itself():
    parser = Bs4HtmlParser()
    assert isinstance(parser, Parser)
    assert (parser.name, parser.component, parser.backend, parser.is_stub) == ("html_bs4", "parser", "html_bs4",
                                                                                False)


def test_bold_short_blocks_are_headings_and_other_blocks_paragraphs():
    doc = _parse(f'<div><span {BOLD}>Item 1A.&#160;&#160;Risk Factors</span></div>'
                 f'<div><span style="font-weight:400">Our business is risky.</span></div>'
                 f'<h2>Overview</h2><p><b>Bold</b> lead-in then plain text.</p>')
    assert [(e.kind, e.text) for e in doc.elements] == [
        ("heading", "Item 1A. Risk Factors"), ("paragraph", "Our business is risky."),
        ("heading", "Overview"), ("paragraph", "Bold lead-in then plain text.")]
    assert [e.seq for e in doc.elements] == [0, 1, 2, 3]


def test_an_explicit_normal_weight_inside_a_bold_block_is_plain():
    doc = _parse(f'<div {BOLD}><span style="font-weight:normal">Not a heading</span></div>')
    assert doc.elements[0].kind == "paragraph"


def test_hidden_inline_xbrl_header_scripts_and_comments_are_skipped():
    doc = _parse('<div style="display:none"><ix:header><ix:hidden>dei:Secret</ix:hidden></ix:header></div>'
                 '<script>var x = 1;</script><!-- a comment --><p hidden>hidden text</p><p>Visible text</p>')
    assert [e.text for e in doc.elements] == ["Visible text"]


def test_a_data_table_becomes_one_markdown_element():
    doc = _parse('<table><tr><td></td><td colspan="3">2024</td><td colspan="3">2023</td></tr>'
                 '<tr><td>Net sales</td><td>$</td><td>391,035</td><td></td><td>$</td><td>383,285</td><td></td></tr>'
                 '<tr><td>Other</td><td>(</td><td>269</td><td>)</td><td></td><td>565</td><td></td></tr></table>')
    assert doc.table_count == 1
    table = doc.elements[0]
    assert table.kind == "table" and is_markdown_table(table.text)
    assert table.text.splitlines()[0] == "|  | 2024 | 2023 |"
    assert "| Net sales | $391,035 | $383,285 |" in table.text
    assert "| Other | (269) | 565 |" in table.text


def test_a_one_row_layout_table_is_read_as_one_text_block():
    # Some filers lay out item headings as a two-cell table; it must stay one heading for section detection.
    doc = _parse(f'<table><tr><td><div><span {BOLD}>Item 7.</span></div></td>'
                 f'<td><div><span {BOLD}>Management’s Discussion</span></div></td></tr></table>')
    assert [(e.kind, e.text) for e in doc.elements] == [("heading", "Item 7. Management’s Discussion")]


def test_a_one_column_table_is_read_as_separate_paragraphs():
    doc = _parse("<table><tr><td>First boxed note.</td></tr><tr><td>Second boxed note.</td></tr></table>")
    assert [(e.kind, e.text) for e in doc.elements] == [("paragraph", "First boxed note."),
                                                       ("paragraph", "Second boxed note.")]


def test_spacer_tables_vanish_and_nested_table_rows_are_not_counted_twice():
    doc = _parse('<table><tr><td>&#160;</td></tr></table>'
                 '<table><tr><td>A</td><td>1</td></tr><tr><td>B</td>'
                 '<td><table><tr><td>x</td><td>y</td></tr><tr><td>z</td><td>w</td></tr></table></td></tr></table>')
    tables = [e for e in doc.elements if e.kind == "table"]
    assert len(tables) == 1
    assert tables[0].text.count("\n") == 2   # header, separator, one data row


def test_running_headers_and_page_numbers_are_removed_but_remembered():
    page = ('<div>Management’s discussion and analysis</div><div>Body of page {n}.</div><div>{n}</div>'
            '<hr style="page-break-after:always"/>')
    doc = _parse("".join(page.format(n=n) for n in range(1, 4)))
    assert [e.text for e in doc.elements] == ["Body of page 1.", "Body of page 2.", "Body of page 3."]
    assert [seq for seq, _ in doc.running_headers] == [0, 1, 2]


def test_non_html_and_empty_documents_raise_parse_error():
    with pytest.raises(ParseError, match="only reads HTML"):
        Bs4HtmlParser().parse(b"%PDF-1.7", "application/pdf")
    with pytest.raises(ParseError, match="empty"):
        Bs4HtmlParser().parse(b"   ")


def test_pathological_nesting_is_a_parse_error_not_a_crash():
    deep = "<span>" * 3000 + "text" + "</span>" * 3000
    with pytest.raises(ParseError, match="nested too deeply"):
        _parse(deep)
