# The parser interface: what every parser must offer, written without any parsing library so callers can depend
# on it cheaply. Takes in a raw document's bytes; gives back a ParsedDocument — the document's readable content as
# an ordered list of elements (heading, paragraph or table), with every table already written as Markdown.
# To add a parser: write one class with `name`, `version` and `parse()` in its own module and register it in
# agent_data/platform.py.

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

# The kinds of element a parser emits; tables carry Markdown text, the others plain text.
ElementKind = Literal["heading", "paragraph", "table"]
ELEMENT_KINDS: frozenset[str] = frozenset({"heading", "paragraph", "table"})

# Content types every HTML parser accepts; the SEC serves 10-Ks as text/html (some XHTML/iXBRL as xhtml+xml).
HTML_CONTENT_TYPES: tuple[str, ...] = ("text/html", "application/xhtml+xml")


@dataclass(frozen=True)
class Element:
    """One block of a document, in reading order: its position, its kind and its text (Markdown for tables)."""

    seq: int
    kind: ElementKind
    text: str


@dataclass(frozen=True)
class ParsedDocument:
    """Everything a parser extracted from one document, plus which parser and version produced it."""

    parser: str
    parser_version: str
    elements: tuple[Element, ...]
    # Running page headers removed from the content, each with the seq of the element that follows it. Long
    # reports often name the current section only there (e.g. "Management's discussion and analysis").
    running_headers: tuple[tuple[int, str], ...] = ()

    @property
    def table_count(self) -> int:
        # How many tables were found; stored per filing so table coverage is easy to check.
        return sum(1 for e in self.elements if e.kind == "table")

    @property
    def char_count(self) -> int:
        # Total text length, a quick size signal for spotting empty or truncated parses.
        return sum(len(e.text) for e in self.elements)


@runtime_checkable
class Parser(Protocol):
    """Turns raw document bytes into ordered elements; raises ParseError when it can't."""

    name: str
    version: str

    def parse(self, content: bytes, content_type: str = "text/html") -> ParsedDocument:
        """Parse one document; raise ParseError for unsupported content or a document that can't be read."""


def is_html(content_type: str | None) -> bool:
    # True for HTML content types, ignoring parameters like "; charset=utf-8" and letter case.
    base = (content_type or "").split(";", 1)[0].strip().lower()
    return base in HTML_CONTENT_TYPES


def is_markdown_table(text: str) -> bool:
    # True when text is a Markdown table: a header row, then a separator row of dashes, all lines framed by "|".
    # Every parser must store tables in this shape; Silver's verify step checks it.
    lines = text.split("\n")
    return (len(lines) >= 2 and all(line.startswith("|") and line.endswith("|") for line in lines)
            and set(lines[1].replace("|", "")) <= {"-"} and "---" in lines[1])
