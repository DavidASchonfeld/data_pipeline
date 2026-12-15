# HTML parser built on BeautifulSoup with Python's own html.parser (no lxml, so no bundled LGPL libiconv).
# Takes in raw HTML bytes; gives back ordered elements: headings (short all-bold or <h1>-<h6> blocks), paragraphs,
# and tables as Markdown. It skips hidden content (e.g. the inline-XBRL header SEC filings carry in a
# display:none block), scripts and styles, page numbers and running headers/footers.
# Light on memory: about 15x the file size at peak (a 12.8 MB 10-K peaks near 200 MiB).

from __future__ import annotations

import re
import warnings
from typing import Any

from agent_data.engine._shared.errors import ParseError, require_extra
from agent_data.engine.parse._text import PAGE_BREAK, clean_text, grid_to_markdown, split_page_furniture, tidy_grid
from agent_data.engine.parse.base import Element, ParsedDocument, is_html

# Bump when the extraction logic changes, so Silver knows to re-parse every filing with the new rules.
PARSER_VERSION = "1"

# Tags that start a new block of text; anything else is inline and joins the surrounding text.
_BLOCK_TAGS = frozenset({"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "blockquote", "center", "pre", "section",
                         "article", "header", "footer", "main", "body", "html", "hr", "h1", "h2", "h3", "h4",
                         "h5", "h6", "tr", "td", "th", "caption"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BOLD_TAGS = frozenset({"b", "strong"})
# Never readable content: code, styling, metadata, and the inline-XBRL header block.
_SKIP_TAGS = frozenset({"script", "style", "head", "title", "noscript", "template", "ix:header"})
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.IGNORECASE)
# How SEC filings mark the end of a printed page (usually <hr style="page-break-after:always">).
_PAGE_BREAK_STYLE = re.compile(r"(?:page-)?break-(?:before|after)\s*:\s*(?:always|page)", re.IGNORECASE)
_FONT_WEIGHT = re.compile(r"font-weight\s*:\s*([a-z0-9]+)", re.IGNORECASE)
_BOLD_WEIGHTS = frozenset({"bold", "bolder", "600", "700", "800", "900"})
# A heading is a short block; longer all-bold text is an emphasised paragraph.
_MAX_HEADING_CHARS = 200
# A cap on colspan so a malformed table can't blow up memory.
_MAX_COLSPAN = 50


class Bs4HtmlParser:
    """Parser for HTML documents using BeautifulSoup + the standard-library html.parser."""

    name = "html_bs4"
    version = PARSER_VERSION
    # Lets platform code and tests tell a real backend apart from a placeholder, like StubBackend does.
    component = "parser"
    backend = name
    is_stub = False

    def parse(self, content: bytes, content_type: str = "text/html") -> ParsedDocument:
        # Build the HTML tree, walk it into elements, then drop page furniture and number what's left.
        if not is_html(content_type):
            raise ParseError(f"{self.name} only reads HTML, got content type {content_type!r}")
        if not isinstance(content, (bytes, bytearray)) or not content.strip():
            raise ParseError("The document is empty")
        soup = _make_soup(bytes(content))
        collector = _Collector()
        try:
            collector.walk(soup, bold=False)
        except RecursionError as exc:  # pathological nesting; fail this document, not the whole run
            raise ParseError("The HTML is nested too deeply to read") from exc
        collector.flush()
        elements, running_headers = _finish(collector.blocks)
        return ParsedDocument(self.name, self.version, elements, running_headers)


def _make_soup(content: bytes) -> Any:
    # Parse with the standard-library parser; iXBRL files start with an <?xml?> line, which bs4 warns about
    # even though reading them as HTML is exactly right, so that one warning is silenced.
    bs4 = require_extra("bs4", "parse")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", bs4.XMLParsedAsHTMLWarning)
        try:
            return bs4.BeautifulSoup(content, "html.parser")
        except Exception as exc:  # html.parser is forgiving; anything it raises means unreadable bytes
            raise ParseError(f"The HTML could not be read: {type(exc).__name__}: {exc}") from exc


def _finish(blocks: list[tuple[str, str]]) -> tuple[tuple[Element, ...], tuple[tuple[int, str], ...]]:
    # Drop page numbers and running headers/footers, then number the remaining blocks in reading order.
    kept, running_headers = split_page_furniture(blocks)
    elements = tuple(Element(seq=i, kind=kind, text=text) for i, (kind, text) in enumerate(kept))  # type: ignore[arg-type]
    return elements, tuple(running_headers)


class _Collector:
    """Walks the HTML tree once, gathering inline text runs into blocks and turning tables into Markdown."""

    def __init__(self) -> None:
        self.blocks: list[tuple[str, str]] = []   # (kind, text); kind PAGE_BREAK marks the end of a page
        self._runs: list[tuple[str, bool]] = []   # (text, is_bold) pieces of the block being built
        self._inline_depth = 0   # >0 while reading a one-row layout table, whose cells must stay one block

    def walk(self, node: Any, bold: bool) -> None:
        # Visit children in order: text joins the current block, block tags close it, tables become Markdown.
        bs4 = require_extra("bs4", "parse")
        for child in node.children:
            if isinstance(child, bs4.element.NavigableString):
                if type(child) is bs4.element.NavigableString:   # skip comments, doctypes, CDATA, <?xml?>
                    self._runs.append((str(child), bold))
                continue
            if not isinstance(child, bs4.element.Tag) or child.name in _SKIP_TAGS or _is_hidden(child):
                continue
            child_bold = _bold_after(child, bold)
            if _PAGE_BREAK_STYLE.search(str(child.get("style", ""))):
                self.flush()
                self.blocks.append((PAGE_BREAK, ""))
            if child.name == "table":
                self.add_table(child, child_bold)
            elif child.name == "br":
                self._runs.append((" ", bold))
            elif child.name in _BLOCK_TAGS and self._inline_depth:
                self._runs.append((" ", bold))
                self.walk(child, child_bold)
            elif child.name in _BLOCK_TAGS:
                self.flush()
                self.walk(child, child_bold)
                self.flush()
            else:
                self.walk(child, child_bold)

    def flush(self) -> None:
        # Close the current block: a short block whose visible text is all bold is a heading, else a paragraph.
        text = clean_text("".join(t for t, _ in self._runs))
        visible = [is_bold for t, is_bold in self._runs if t.strip()]
        self._runs = []
        if text:
            heading = all(visible) and len(text) <= _MAX_HEADING_CHARS
            self.blocks.append(("heading" if heading else "paragraph", text))

    def add_table(self, table: Any, bold: bool) -> None:
        # A real data table becomes one Markdown element; a layout table (one row or one column of text,
        # often used to lay out a heading like "Item 1A. | Risk Factors") is read as ordinary text instead.
        self.flush()
        rows = _own_rows(table)
        grid = tidy_grid([_row_cells(r) for r in rows])
        if not grid:
            return
        if len(grid) == 1 or len(grid[0]) == 1:
            self._walk_layout_table(rows, single_row=len(grid) == 1, bold=bold)
        else:
            self.blocks.append(("table", grid_to_markdown(grid)))

    def _walk_layout_table(self, rows: list[Any], single_row: bool, bold: bool) -> None:
        # One row: its cells form one block ("Item 1A." + "Risk Factors"). One column: each row is its own block.
        self._inline_depth += single_row
        try:
            for row in rows:
                for cell in row.find_all(["td", "th"], recursive=False):
                    self._runs.append((" ", bold))
                    self.walk(cell, _bold_after(cell, bold))
                if not single_row:
                    self.flush()
        finally:
            self._inline_depth -= single_row
        self.flush()


def _own_rows(table: Any) -> list[Any]:
    # The table's own rows (inside thead/tbody/tfoot too), not rows of tables nested inside its cells.
    return [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]


def _row_cells(row: Any) -> list[str]:
    # A row's cell texts, with each merged cell (colspan) followed by empty cells so columns line up.
    cells: list[str] = []
    for cell in row.find_all(["td", "th"], recursive=False):
        cells.append(cell.get_text(" "))
        cells.extend([""] * (_colspan(cell) - 1))
    return cells


def _colspan(cell: Any) -> int:
    # How many columns a cell spans; junk or huge values fall back to a safe number.
    try:
        return max(1, min(int(str(cell.get("colspan", "1")).strip()), _MAX_COLSPAN))
    except ValueError:
        return 1


def _is_hidden(tag: Any) -> bool:
    # True for elements styled display:none or marked hidden; their text is never shown to a reader.
    return tag.has_attr("hidden") or bool(_HIDDEN_STYLE.search(str(tag.get("style", ""))))


def _bold_after(tag: Any, inherited: bool) -> bool:
    # Whether text inside this tag is bold: <b>/<strong>/<h1>-<h6> make it bold, an inline font-weight sets it
    # either way (so "font-weight:400" inside a bold block is plain), otherwise it keeps the parent's boldness.
    if tag.name in _BOLD_TAGS or tag.name in _HEADING_TAGS:
        return True
    weight = _FONT_WEIGHT.search(str(tag.get("style", "")))
    return weight.group(1).lower() in _BOLD_WEIGHTS if weight else inherited
