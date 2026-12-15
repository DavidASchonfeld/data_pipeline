# Library-free helpers every parser shares: whitespace clean-up, turning a grid of table cells into tidy
# Markdown, and dropping page furniture (page numbers, repeated headers/footers). Keeping them here means the bs4
# and Docling adapters produce the same table format and the same clean text.

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

_WHITESPACE = re.compile(r"\s+")
# A block that is only a page number ("12", "F-3", "ii") is page furniture, not content.
_PAGE_NUMBER = re.compile(r"^(?:[A-Z]-)?\d{1,3}$|^[ivxlc]{1,6}$", re.IGNORECASE)
# Currency signs and opening brackets that SEC tables put in their own cell, joined onto the number to their right.
_PREFIX_CELLS = frozenset({"$", "€", "£", "¥", "(", "$("})
# Closing marks that SEC tables put in their own cell, to be joined onto the number to their left.
_SUFFIX_CELLS = frozenset({")", "%", ")%", "%)", "pts", "bps"})
# Running headers/footers sit this many blocks either side of a page break and repeat at least this often.
_NEAR_BREAK = 3
_MIN_REPEATS = 3
# Running headers are short page titles; a repeated long paragraph is content (boilerplate), not furniture.
_MAX_HEADER_CHARS = 120
# A running header has real words; bullets, "(1)" footnote marks and rules ("_____") are never furniture.
_HAS_WORDS = re.compile(r"[^\W\d_]{3,}")
# Marker kind a parser puts between pages; never stored, only used to find page furniture.
PAGE_BREAK = "page_break"
# Number spacing inside table cells: "( 5,311 )" -> "(5,311)", "$ 93,736" -> "$93,736", "24.1 %" -> "24.1%".
_CELL_SPACING = ((re.compile(r"\(\s+"), "("), (re.compile(r"\s+([)%])"), r"\1"),
                 (re.compile(r"([$€£¥])\s+(?=[\d(.])"), r"\1"))


def clean_text(text: str) -> str:
    # Collapse every run of whitespace (including non-breaking spaces) to one space and trim the ends.
    return _WHITESPACE.sub(" ", text.replace("\u200b", "")).strip()   # also drop zero-width spaces


def is_page_furniture(text: str) -> bool:
    # True for a block that is only a page number.
    return bool(_PAGE_NUMBER.match(text))


def split_page_furniture(blocks: Sequence[tuple[str, str]]) -> tuple[list[tuple[str, str]], list[tuple[int, str]]]:
    # Separate running headers/footers and page numbers from content. Blocks are (kind, text) in reading order,
    # with (PAGE_BREAK, "") markers between pages. A text block is furniture when it sits next to a page break
    # and is a page number or repeats in those spots. Returns the content blocks, plus each removed repeated line
    # with the index of the content block that follows it (running headers often name the section, e.g. MD&A).
    near = _blocks_near_breaks(blocks)
    counts = Counter(blocks[i][1] for i in near)
    furniture = {i for i in near if is_page_furniture(blocks[i][1])
                 or (counts[blocks[i][1]] >= _MIN_REPEATS and len(blocks[i][1]) <= _MAX_HEADER_CHARS
                     and _HAS_WORDS.search(blocks[i][1]))}
    kept: list[tuple[str, str]] = []
    headers: list[tuple[int, str]] = []
    for i, (kind, text) in enumerate(blocks):
        if kind == PAGE_BREAK:
            continue
        if i in furniture:
            if not is_page_furniture(text):
                headers.append((len(kept), text))
            continue
        kept.append((kind, text))
    return kept, headers


def _blocks_near_breaks(blocks: Sequence[tuple[str, str]]) -> set[int]:
    # Indexes of the non-table text blocks within _NEAR_BREAK text blocks before or after any page break.
    text_idx = [i for i, (kind, _) in enumerate(blocks) if kind not in (PAGE_BREAK, "table")]
    position = {block_i: n for n, block_i in enumerate(text_idx)}
    near: set[int] = set()
    for i, (kind, _) in enumerate(blocks):
        if kind != PAGE_BREAK:
            continue
        after = next((position[j] for j in range(i + 1, len(blocks)) if j in position), len(text_idx))
        near.update(text_idx[max(0, after - _NEAR_BREAK):after + _NEAR_BREAK])
    return near


def tidy_grid(rows: Sequence[Sequence[str]]) -> list[list[str]]:
    # Clean a raw table grid: equal row widths, "$" / ")" / "%" cells joined to their numbers, empty columns and
    # empty rows removed. Returns [] when nothing readable is left (a spacer or layout-only table).
    width = max((len(r) for r in rows), default=0)
    grid = [_join_symbol_cells([_clean_cell(c) for c in r] + [""] * (width - len(r))) for r in rows]
    grid = [row for row in grid if any(row)]
    return _merge_sparse_columns(grid)


def _clean_cell(text: str) -> str:
    # One table cell's text with tidy whitespace and numbers written the usual way.
    text = clean_text(text)
    for pattern, replacement in _CELL_SPACING:
        text = pattern.sub(replacement, text)
    return text


def _merge_sparse_columns(grid: list[list[str]]) -> list[list[str]]:
    # SEC tables give each figure several narrow columns ("$", number, ")"), so a year header and its values can
    # land in neighbouring columns. Merge each column into the one on its left when no row uses both, and drop
    # columns that are empty everywhere; what's left lines headers up with their numbers.
    if not grid:
        return []
    groups: list[list[int]] = []
    for col in range(len(grid[0])):
        if not any(row[col] for row in grid):
            continue
        # The first column holds the row labels, so it never absorbs a figure column.
        if len(groups) > 1 and all(not (row[col] and any(row[c] for c in groups[-1])) for row in grid):
            groups[-1].append(col)
        else:
            groups.append([col])
    return [[" ".join(row[c] for c in group if row[c]) for group in groups] for row in grid]


def _join_symbol_cells(row: list[str]) -> list[str]:
    # SEC tables split "$ | 1,234 | )" across cells; join currency signs rightwards and closing marks leftwards.
    out = list(row)
    for i, cell in enumerate(out):
        if cell in _PREFIX_CELLS:
            j = next((k for k in range(i + 1, len(out)) if out[k]), None)
            if j is not None:
                out[j], out[i] = cell + out[j], ""
        elif cell in _SUFFIX_CELLS:
            j = next((k for k in range(i - 1, -1, -1) if out[k]), None)
            if j is not None:
                out[j], out[i] = out[j] + cell, ""
    return out


def grid_to_markdown(grid: Sequence[Sequence[str]]) -> str:
    # Write a tidy grid as a GitHub-style Markdown table: the first row is the header, then a |---| separator.
    if not grid:
        return ""
    width = len(grid[0])
    lines = [_markdown_row(grid[0]), "|" + "|".join(["---"] * width) + "|"]
    lines += [_markdown_row(row) for row in grid[1:]]
    return "\n".join(lines)


def _markdown_row(cells: Sequence[str]) -> str:
    # One Markdown table row; a literal "|" inside a cell is escaped so it can't split the cell.
    return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"
