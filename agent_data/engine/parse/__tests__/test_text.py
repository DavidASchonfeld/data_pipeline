# Tests for the shared parse helpers: whitespace, SEC table clean-up into Markdown, and page furniture.

from __future__ import annotations

from agent_data.engine.parse._text import (
    PAGE_BREAK,
    clean_text,
    grid_to_markdown,
    is_page_furniture,
    split_page_furniture,
    tidy_grid,
)
from agent_data.engine.parse.base import is_html, is_markdown_table


def test_clean_text_collapses_whitespace_and_non_breaking_spaces():
    assert clean_text("  Item\xa01A.​ \n Risk  ") == "Item 1A. Risk"


def test_tidy_grid_lines_sec_figures_up_under_their_year():
    # SEC layout: each figure is "$" | number | ")" in narrow columns, the year header sits in another one.
    raw = [["", "2024", "", "", "2023", "", ""],
           ["Net income", "", "$", "93,736", "", "$", "96,995"],
           ["Foreign earnings", "(5,311", ")", "", "(5,744", ")", ""],
           ["Tax rate", "24.1", "%", "", "14.7", "%", ""]]
    assert tidy_grid(raw) == [["", "2024", "2023"],
                              ["Net income", "$93,736", "$96,995"],
                              ["Foreign earnings", "(5,311)", "(5,744)"],
                              ["Tax rate", "24.1%", "14.7%"]]


def test_tidy_grid_drops_empty_rows_and_columns_and_tidies_number_spacing():
    raw = [["", "", ""], ["A", "", "( 1,2 )"], ["B", "", "$ 7"]]
    assert tidy_grid(raw) == [["A", "(1,2)"], ["B", "$7"]]


def test_tidy_grid_of_an_empty_or_spacer_table_is_empty():
    assert tidy_grid([]) == []
    assert tidy_grid([["", " "], ["\xa0", ""]]) == []


def test_grid_to_markdown_writes_a_header_separator_and_escapes_pipes():
    md = grid_to_markdown([["Name", "Value"], ["a|b", "1"]])
    assert md == "| Name | Value |\n|---|---|\n| a\\|b | 1 |"
    assert is_markdown_table(md)


def test_is_markdown_table_rejects_plain_text_and_missing_separator():
    assert not is_markdown_table("just text")
    assert not is_markdown_table("| a | b |\n| c | d |")
    assert grid_to_markdown([]) == ""


def test_page_numbers_are_furniture_but_short_words_are_not():
    assert is_page_furniture("12") and is_page_furniture("F-3") and is_page_furniture("ii")
    assert not is_page_furniture("None.") and not is_page_furniture("2024 compared with 2023")


def test_split_page_furniture_removes_running_headers_next_to_page_breaks_and_keeps_their_positions():
    page = lambda n, body: [("paragraph", "Management’s discussion and analysis"), ("paragraph", body),  # noqa: E731
                            ("paragraph", str(n)), (PAGE_BREAK, "")]
    blocks = page(1, "First page text") + page(2, "Second page text") + page(3, "Third page text")
    kept, headers = split_page_furniture(blocks)
    assert kept == [("paragraph", "First page text"), ("paragraph", "Second page text"),
                    ("paragraph", "Third page text")]
    assert headers == [(0, "Management’s discussion and analysis"), (1, "Management’s discussion and analysis"),
                       (2, "Management’s discussion and analysis")]


def test_split_page_furniture_keeps_repeated_content_far_from_page_breaks_and_wordless_markers():
    body = [("paragraph", "partially offset by")] * 5 + [("paragraph", "(1)")] * 4
    blocks = ([("paragraph", f"intro {n}") for n in range(4)] + body
              + [("paragraph", f"closing line {n}") for n in range(4)] + [(PAGE_BREAK, "")])
    kept, headers = split_page_furniture(blocks)
    assert kept.count(("paragraph", "partially offset by")) == 5
    assert kept.count(("paragraph", "(1)")) == 4
    assert headers == []


def test_is_html_ignores_parameters_and_case():
    assert is_html("text/html; charset=utf-8") and is_html("Application/XHTML+XML")
    assert not is_html("application/pdf") and not is_html(None)
