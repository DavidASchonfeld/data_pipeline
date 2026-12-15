# HTML parser built on Docling (the docling-slim package with only its HTML reader: no torch, no ML models).
# Takes in raw HTML bytes; gives back the same elements as html_bs4 — headings, paragraphs and Markdown tables —
# so the two are interchangeable behind the Parser interface (PARSER=docling picks this one).
# Docling recognises SEC inline-XBRL files as "XBRL" and would refuse them as HTML, so I call its HTML reader
# directly instead of going through its format-sniffing converter. Tables reuse the shared clean-up (_text.py).

from __future__ import annotations

from importlib import metadata
from io import BytesIO
from typing import Any

from agent_data.engine._shared.errors import ParseError, require_extra
from agent_data.engine.parse._text import clean_text, grid_to_markdown, is_page_furniture, tidy_grid
from agent_data.engine.parse.base import Element, ParsedDocument, is_html

# Bump when my mapping logic changes; Docling's own version is appended so a Docling upgrade re-parses too.
ADAPTER_VERSION = "1"
# Docling labels that mean "this text is a heading".
_HEADING_LABELS = frozenset({"title", "section_header"})
# Docling labels that are page furniture or captions I don't keep as content.
_SKIP_LABELS = frozenset({"page_header", "page_footer", "caption", "footnote_marker"})


class DoclingHtmlParser:
    """Parser for HTML documents using Docling's HTML reader."""

    name = "docling"
    # Lets platform code and tests tell a real backend apart from a placeholder, like StubBackend does.
    component = "parser"
    backend = name
    is_stub = False

    @property
    def version(self) -> str:
        # My adapter version plus Docling's, e.g. "1+docling-2.152.0".
        try:
            return f"{ADAPTER_VERSION}+docling-{metadata.version('docling-slim')}"
        except metadata.PackageNotFoundError:
            return f"{ADAPTER_VERSION}+docling-unknown"

    def parse(self, content: bytes, content_type: str = "text/html") -> ParsedDocument:
        # Convert with Docling, then map its items (in reading order) onto plain elements.
        if not is_html(content_type):
            raise ParseError(f"{self.name} only reads HTML, got content type {content_type!r}")
        if not isinstance(content, (bytes, bytearray)) or not content.strip():
            raise ParseError("The document is empty")
        document = _convert(bytes(content))
        blocks = [block for item, _level in document.iterate_items() if (block := _to_block(item, document))]
        elements = tuple(Element(seq=i, kind=kind, text=text) for i, (kind, text) in enumerate(blocks))
        return ParsedDocument(self.name, self.version, elements)


def _convert(content: bytes) -> Any:
    # Run Docling's HTML reader on the bytes; any failure inside Docling becomes a ParseError.
    backend_mod = require_extra("docling.backend.html_backend", "docling")
    models = require_extra("docling.datamodel.base_models", "docling")
    documents = require_extra("docling.datamodel.document", "docling")
    try:
        source = documents.InputDocument(path_or_stream=BytesIO(content), format=models.InputFormat.HTML,
                                         backend=backend_mod.HTMLDocumentBackend, filename="document.html")
        return source._backend.convert()   # the reader the converter would call, minus its format sniffing
    except Exception as exc:  # Docling raises many types; wrap them all with the document-level message
        raise ParseError(f"Docling could not read the HTML: {type(exc).__name__}: {exc}") from exc


def _to_block(item: Any, document: Any) -> tuple[str, str] | None:
    # One Docling item as (kind, text), or None for pictures, furniture and empty items.
    label = str(getattr(item, "label", "")).rsplit(".", 1)[-1].lower()
    if label in _SKIP_LABELS:
        return None
    if label == "table":
        grid = tidy_grid(_own_cells(item.data.grid))
        return ("table", grid_to_markdown(grid)) if len(grid) > 1 and len(grid[0]) > 1 else _flat(grid)
    text = clean_text(getattr(item, "text", "") or "")
    if not text or is_page_furniture(text):
        return None
    return ("heading" if label in _HEADING_LABELS else "paragraph", text)


def _own_cells(grid: Any) -> list[list[str]]:
    # Docling repeats a merged cell's text in every grid slot it covers; keep it only where the cell starts.
    return [[cell.text if (getattr(cell, "start_row_offset_idx", r), getattr(cell, "start_col_offset_idx", c))
             == (r, c) else "" for c, cell in enumerate(row)] for r, row in enumerate(grid)]


def _flat(grid: list[list[str]]) -> tuple[str, str] | None:
    # A one-row or one-column "table" is layout, not data: keep its text as a paragraph.
    text = clean_text(" ".join(cell for row in grid for cell in row))
    return ("paragraph", text) if text else None
