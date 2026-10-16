"""Backward-compatible wrapper for the redesigned statement reader API.

This module keeps older imports working while delegating all extraction to the
new SOLID-oriented service and reader architecture.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from book_keeper.statement_readers.api import extract_transactions


def extract_credit_card_transactions(
    pdf_paths: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Extract credit card transactions through the canonical API."""

    return extract_transactions(pdf_paths)


def main(argv: Sequence[str] | None = None) -> int:
    """Run local extraction for supplied PDFs and print JSON output."""

    parser = argparse.ArgumentParser(
        description="Extract financial transactions from statement PDFs."
    )
    parser.add_argument(
        "pdfs", nargs="*", type=str, help="Statement PDFs to parse."
    )
    args = parser.parse_args(argv)

    locations = args.pdfs or [
        str(path) for path in sorted(Path.cwd().glob("*.pdf"))
    ]
    print(json.dumps(extract_transactions(locations), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
