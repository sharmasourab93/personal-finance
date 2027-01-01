"""Turn the pages into tables and lines in printed order."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from book_keeper.statement_readers.readers.cdsl_cas.layout import label
from book_keeper.statement_readers.readers.investment_pdf import clean, require

if TYPE_CHECKING:
    from pdfplumber.page import Page

# The top of an item, its kind ("table" or "line"), and its rows or text.
type _Item = tuple[float, str, object]


def english(page: Page) -> Page:
    """Drop the Hindi text, which is printed over the English text."""
    return page.filter(
        lambda item: item["object_type"] != "char"
        or "Mangal" not in item.get("fontname", "")
    )


def printed_items(pages: list[Page]) -> Iterator[tuple[str, object]]:
    """Yield the items below the banner, once every page number is checked."""
    printed = []
    for index, page in enumerate(pages[1:], start=1):
        items = _items(english(page))
        page.close()
        numbers = [
            match.groups()
            for _, kind, text in items
            if kind == "line"
            and (match := re.fullmatch(r"Page (\d+) of (\d+)", text))
        ]
        require(
            numbers == [(str(index), str(len(pages) - 1))], "cas_page_number"
        )
        printed.append(items)
    for items in printed:
        for _, kind, content in _below_banner(items):
            yield kind, content


def _items(page: Page) -> list[_Item]:
    """List tables and the lines between them in printed order."""
    tables = page.find_tables()
    items = [(table.bbox[1], "table", table.extract()) for table in tables]
    for line in page.extract_text_lines():
        middle = (line["top"] + line["bottom"]) / 2
        if not any(t.bbox[1] <= middle <= t.bbox[3] for t in tables):
            items.append((line["top"], "line", clean(line["text"])))
    return sorted(items, key=lambda item: item[0])


def _below_banner(items: list[_Item]) -> list[_Item]:
    """Leave out the banner, which ends with the navigation table."""
    for index, (_, kind, content) in enumerate(items):
        if (
            kind == "table"
            and len(content[0]) in (6, 7)
            and label(content[0][0]).startswith("summary of")
        ):
            return items[index + 1 :]
    # Earlier pages have no navigation table. No section starts there.
    return items
