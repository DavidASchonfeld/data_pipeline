# ADR 0012: Parsing filings into Silver: one Parser interface, BeautifulSoup by default, quarantine instead of guessing

- Status: Accepted (live in-pod measurement to be added after the first deploy)
- Date: 2026-11-24

## Context
The Silver step turns each raw 10-K in Bronze (exact SEC HTML, 1.5–13 MB each) into ordered elements: headings, paragraphs and tables. Every element is labelled with its 10-K item ("Item 1A Risk Factors", "Item 7 MD&A", ...). Later steps chunk and embed these elements, so the quality of the parse decides what search can find.

My plan said to evaluate Docling against a plain BeautifulSoup parser. If Docling stayed under about 1.2 GiB of memory in the 3 GiB scheduler pod and didn't bring torch with it, it could become the default. Three questions came up along the way:
1. Which parser runs by default on each profile (aws, azure, local)?
2. What happens to a filing whose required items (1A and 7) can't be found?
3. Which HTML engine sits under BeautifulSoup? The fast one, lxml, has a licensing catch.

## Decision
**One `Parser` interface, two adapters, chosen by config.** `engine/parse/base.py` defines `Parser.parse(bytes) -> ParsedDocument`, and `html_bs4` and `docling` both implement it. `PARSER=html_bs4|docling` picks one through `platform.get_parser()`. Both adapters share one table clean-up step, so a table looks the same whichever parser read it (Markdown, one column per year, `$`, `(` and `%` joined to their numbers).

**`html_bs4` is the default on every profile.** Docling stays an optional extra (`pip install 'agent-data[docling]'`) that anyone can switch on with `PARSER=docling`. Measured on the same 5 FY2024 10-Ks (AAPL, CAT, JPM, NEE, PLD) on a laptop:

| | html_bs4 | Docling (docling-slim, HTML only) |
|---|---|---|
| Peak memory | 220–230 MiB | 460–530 MiB |
| torch pulled in | no | no (the slim HTML-only install has no ML models) |
| Speed | 1–8 s per filing | 3–17x slower |
| Tables | clean Markdown | same Markdown (after the shared clean-up) |
| Items 1A + 7 found | 5 of 5 | 4 of 5 (no running headers, so it misses JPM's layout) |
| Extra install | none (bs4 is already in ml-venv) | about 45 packages, 236 MB |

Docling passes the memory rule, so memory isn't the reason. The reason is that on SEC HTML it is slower, finds less, and adds weight, while bringing nothing BeautifulSoup lacks. Docling's real strength is PDFs and scanned pages, and that needs its ML models, which this project doesn't need for 10-K HTML. So it doesn't become the default on local or azure either; one default everywhere also keeps results comparable across profiles.

**Python's built-in `html.parser`, not lxml.** lxml's prebuilt wheels statically link GNU libiconv, which is LGPL-2.1. On the test filings `html.parser` gave the same text with the same peak memory and was only about 1.5x slower, so the default install has no LGPL code. lxml only arrives with the optional Docling extra (recorded in `THIRD_PARTY_NOTICES.md`).

**Quarantine instead of guessing.** A filing is accepted into Silver only when Item 1A and Item 7 are both found with a real body (at least 1,000 characters). Otherwise it gets a `silver/filings` row with `status=quarantined` and a reason, and no element rows, so Gold never sees it. The raw file stays untouched in Bronze. The reasons are:
- `missing_item_1a`, `missing_item_7`, `missing_items_1a_7`
- `hash_mismatch` (the stored bytes don't match Bronze's SHA-256)
- `unsupported_content_type`
- `parse_failed`
- `empty_document`

A quarantine is a data outcome, so it doesn't fail the DAG task. It shows up in the run summary and in the table.

**Items are found on elements, with one fallback.** The section finder works on parsed elements, so table-of-contents rows (which sit inside tables) are never mistaken for section starts. When an item appears twice, the longer body wins. Some long reports, JPMorgan's for one, replace Item 7 with a one-line "see pages 50–150". For a required item only, I then fall back to the **running page header** that names the section ("Management's discussion and analysis"). The parser removes running headers from the text (they repeat on every page) but keeps them, with their positions, for exactly this purpose. `silver/filings.sections_from_running_headers` records when the fallback was used.

## Alternatives considered
- **Docling as the default on local/azure (the original plan).** Rejected for HTML 10-Ks because of the numbers above. It stays available through one setting.
- **lxml under BeautifulSoup.** About 1.5x faster, but it brings LGPL-2.1 code (libiconv) into the default install for a small gain.
- **Accept every filing and label what I can.** Simpler, but a filing without its risk factors or MD&A would silently weaken search. A quarantine with a reason is visible and can be fixed.
- **Page-number mapping for cross-referenced items.** Precise in theory, but it needs page numbers that HTML doesn't reliably carry. Running headers name the section directly.

## Consequences
- **Wins:**
  - A light, fast default (about 230 MiB, no new packages on the box).
  - Clean Markdown tables from either parser.
  - Every Bronze filing ends up either parsed or quarantined with a stated reason.
  - Changing parser is a config change.
- **Trade-offs:**
  - The item finder and table clean-up are rules written for SEC HTML. A filer with an unusual layout may be quarantined until a rule is added, and the quarantine reason shows where to look.
  - Docling's output differs slightly (more, smaller elements), so switching parser re-parses every filing (the parser name and version are part of the "already parsed?" check).
- **Still to record:** the same comparison measured inside the scheduler pod (5 filings, peak memory per parser), after the first deploy of this step.
