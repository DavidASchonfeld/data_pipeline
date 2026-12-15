# Small, realistic 10-K HTML documents for offline Silver tests: a table of contents, bold item headings, a data
# table, page breaks with running headers, and variants that lack Items 1A/7 or point to them by page number.

from __future__ import annotations

from collections.abc import Sequence

BOLD = 'style="font-weight:700"'
PAGE_BREAK = '<hr style="page-break-after:always"/>'
# Long enough that a real section passes the "real body" threshold (1,000 characters).
FILLER = "This paragraph describes the company's business in plain and careful detail. " * 16


def toc(items: Sequence[str]) -> str:
    # A table-of-contents table listing each item with a page number (items here must never become sections).
    rows = "".join(f"<tr><td>Item {code}.</td><td>Title {code}</td><td>{n}</td></tr>" for n, code in
                   enumerate(items, start=3))
    return f"<table>{rows}</table>"


def item(code: str, title: str, body: str = FILLER) -> str:
    # One item: a bold heading, a body paragraph, and a page break.
    return f'<div><span {BOLD}>Item {code}.&#160;{title}</span></div><div>{body}</div>{PAGE_BREAK}'


def ten_k(items: Sequence[tuple[str, str]] = (("1", "Business"), ("1A", "Risk Factors"),
                                                ("7", "Management’s Discussion and Analysis"),
                                                ("8", "Financial Statements"))) -> bytes:
    # A 10-K with a cover line, a TOC, the given items, and one data table inside Item 7's page.
    codes = [code for code, _ in items]
    body = "".join(item(code, title) for code, title in items)
    table = ("<table><tr><td></td><td>2024</td><td>2023</td></tr>"
             "<tr><td>Revenue</td><td>$</td><td>100</td><td>$</td><td>90</td></tr></table>")
    html = (f'<?xml version="1.0"?><html><body><div style="display:none"><ix:header>hidden</ix:header></div>'
            f"<div>UNITED STATES SECURITIES AND EXCHANGE COMMISSION</div>{toc(codes)}{PAGE_BREAK}{body}{table}"
            "</body></html>")
    return html.encode()


def annual_report_style() -> bytes:
    # Item 7 is a one-line page pointer; the real MD&A sits on pages whose running header names it.
    pointer = "Management’s discussion and analysis appears on pages 50–150 of this report."
    mdna_pages = "".join(f"<div>Management’s discussion and analysis</div><div>{FILLER}</div><div>{n}</div>"
                         f"{PAGE_BREAK}" for n in range(50, 53))
    notes_pages = "".join(f"<div>Notes to consolidated financial statements</div><div>Note text {n}.</div>"
                          f"<div>{n}</div>{PAGE_BREAK}" for n in range(60, 63))
    body = (item("1", "Business") + item("1A", "Risk Factors") + item("7", "Management’s Discussion", pointer)
            + item("8", "Financial Statements", "The financial statements appear on pages 160–300."))
    return f"<html><body>{body}{mdna_pages}{notes_pages}</body></html>".encode()
