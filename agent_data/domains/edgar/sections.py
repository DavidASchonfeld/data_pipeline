# Finds the numbered "Items" of a 10-K (Item 1 Business, Item 1A Risk Factors, Item 7 MD&A, ...) in a parsed
# filing and labels every element with the item it belongs to. Takes in the parser's elements (plus any running
# page headers); gives back a SectionMap. Works on elements, not raw text, so table-of-contents rows (which sit
# inside tables) are never mistaken for section starts.
# If an item appears more than once (a cross-reference, a TOC line written as text) the occurrence with the
# longest body wins. Some long reports (JPMorgan's, for one) replace an Item with a one-line "see pages 50-150"
# pointer; for the items I require, I then fall back to the running page header that names the section.

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from agent_data.engine.parse.base import Element

# Every 10-K item in filing order with its official name (used as section_title).
ITEM_TITLES: dict[str, str] = {
    "1": "Business", "1A": "Risk Factors", "1B": "Unresolved Staff Comments", "1C": "Cybersecurity",
    "2": "Properties", "3": "Legal Proceedings", "4": "Mine Safety Disclosures",
    "5": "Market for Registrant's Common Equity, Related Stockholder Matters and Issuer Purchases of Equity "
         "Securities",
    "6": "[Reserved]",
    "7": "Management's Discussion and Analysis of Financial Condition and Results of Operations",
    "7A": "Quantitative and Qualitative Disclosures About Market Risk",
    "8": "Financial Statements and Supplementary Data",
    "9": "Changes in and Disagreements with Accountants on Accounting and Financial Disclosure",
    "9A": "Controls and Procedures", "9B": "Other Information",
    "9C": "Disclosure Regarding Foreign Jurisdictions that Prevent Inspections",
    "10": "Directors, Executive Officers and Corporate Governance", "11": "Executive Compensation",
    "12": "Security Ownership of Certain Beneficial Owners and Management and Related Stockholder Matters",
    "13": "Certain Relationships and Related Transactions, and Director Independence",
    "14": "Principal Accountant Fees and Services", "15": "Exhibits and Financial Statement Schedules",
    "16": "Form 10-K Summary",
}

# The items every 10-K must have for Silver to accept it; a filing missing either is quarantined.
REQUIRED_ITEMS: tuple[str, ...] = ("1A", "7")

# Names a running page header may use for a required item (compared after normalising case and quotes).
_RUNNING_HEADER_NAMES: dict[str, tuple[str, ...]] = {
    "1A": ("risk factors",),
    "7": ("management's discussion and analysis", "md&a"),
}

# "Item 1A.", "ITEM 7 —", "Item 1.Business.", "Items 1 and 2." — the code is the first number plus letter.
_ITEM_HEADER = re.compile(r"^\s*items?\s+(\d{1,2}[a-d]?)(?![\d.,]*\d)(?:\s*(?:and|&|,)\s*\d{1,2}[a-d]?)?\s*[.:\-–—]?",
                          re.IGNORECASE)
# A section heading is short; a long block starting with "Item 7" is a sentence that mentions it.
_MAX_HEADER_CHARS = 250
# Running headers are short page titles; longer repeated lines are something else.
_MAX_RUNNING_HEADER_CHARS = 120
# A required item counts as found only with a real body; "see pages 50-150" pointers are far shorter.
_MIN_REQUIRED_CHARS = 1000


@dataclass(frozen=True)
class Section:
    """One item's place in the filing: elements [start, end) by seq, its size and how it was found."""

    code: str
    title: str
    start: int
    end: int
    chars: int
    method: str   # "item_header" or "running_header"


@dataclass
class SectionMap:
    """The item each element belongs to (None before the first item, e.g. the cover page) and the items found."""

    labels: list[str | None]
    sections: dict[str, Section] = field(default_factory=dict)

    def found(self, code: str) -> bool:
        # True when the item was located with a real body (not just a header or a page pointer).
        section = self.sections.get(code)
        return section is not None and section.chars >= _MIN_REQUIRED_CHARS

    def missing_required(self) -> list[str]:
        # The required items that weren't found, in filing order.
        return [code for code in REQUIRED_ITEMS if not self.found(code)]

    def codes_in_order(self) -> list[str]:
        # The items found, sorted by where they start in the filing.
        return [s.code for s in sorted(self.sections.values(), key=lambda s: s.start)]


def item_code(element: Element) -> str | None:
    # The item code if this element is an item heading ("Item 1A. Risk Factors" -> "1A"), else None.
    if element.kind == "table" or len(element.text) > _MAX_HEADER_CHARS:
        return None
    match = _ITEM_HEADER.match(element.text)
    if not match or match.group(1).upper() not in ITEM_TITLES:
        return None
    rest = element.text[match.end():].strip()
    return None if rest[:1].islower() else match.group(1).upper()   # "Item 1A of this report..." is prose


def find_sections(elements: Sequence[Element], running_headers: Sequence[tuple[int, str]] = ()) -> SectionMap:
    # Locate every item, label each element with its item, then patch in required items from running headers.
    sizes = [len(e.text) for e in elements]
    headers = [(i, code) for i, e in enumerate(elements) if (code := item_code(e))]
    chosen = _longest_occurrences(headers, sizes)
    result = SectionMap(labels=_label(chosen, len(elements)))
    for code, (start, end) in chosen.items():
        result.sections[code] = Section(code, ITEM_TITLES[code], start, end, sum(sizes[start:end]), "item_header")
    for code in result.missing_required():
        span = _running_header_span(code, running_headers, len(elements))
        if span and sum(sizes[span[0]:span[1]]) >= _MIN_REQUIRED_CHARS:
            result.labels[span[0]:span[1]] = [code] * (span[1] - span[0])
            result.sections[code] = Section(code, ITEM_TITLES[code], span[0], span[1], sum(sizes[span[0]:span[1]]),
                                            "running_header")
    return result


def _longest_occurrences(headers: list[tuple[int, str]], sizes: list[int]) -> dict[str, tuple[int, int]]:
    # For each item code keep the occurrence whose body (up to the next item heading of any code) is longest.
    best: dict[str, tuple[int, int, int]] = {}
    for n, (pos, code) in enumerate(headers):
        end = headers[n + 1][0] if n + 1 < len(headers) else len(sizes)
        chars = sum(sizes[pos:end])
        if code not in best or chars > best[code][2]:
            best[code] = (pos, end, chars)
    return {code: (pos, end) for code, (pos, end, _) in best.items()}


def _label(chosen: dict[str, tuple[int, int]], count: int) -> list[str | None]:
    # Every element from a chosen heading up to the next chosen heading belongs to that item.
    labels: list[str | None] = [None] * count
    starts = sorted((pos, code) for code, (pos, _) in chosen.items())
    for n, (pos, code) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else count
        labels[pos:end] = [code] * (end - pos)
    return labels


def _running_header_span(code: str, running_headers: Sequence[tuple[int, str]], count: int) -> tuple[int, int] | None:
    # From the first page whose running header names the item to the start of the page after its last such page.
    names = _RUNNING_HEADER_NAMES.get(code, ())
    hits = [n for n, (_, text) in enumerate(running_headers) if _normalise(text).startswith(names)]
    if not hits:
        return None
    start = running_headers[hits[0]][0]
    after_last = running_headers[hits[-1] + 1:]
    end = next((seq for seq, text in after_last if not _normalise(text).startswith(names)), count)
    return (start, end) if end > start else None


def _normalise(text: str) -> str:
    # Lower-case with straight apostrophes, so "Management’s Discussion" matches "management's discussion";
    # anything long can't be a section name, so it normalises to "" and never matches.
    if len(text) > _MAX_RUNNING_HEADER_CHARS:
        return ""
    return text.replace("\u2019", "'").replace("\u2018", "'").strip().lower()
