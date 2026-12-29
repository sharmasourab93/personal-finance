"""Identify a document that arrives under unreliable filenames."""

from __future__ import annotations

import json
from hashlib import sha256

from book_keeper.statement_readers.exceptions import StatementValidationError


def document_key(reader_key: str, account: str, *identity: str) -> str:
    """Hash what makes a document unique, such as its period or note number.

    A corrected document must give the same key, so never include amounts.
    Stored rows depend on this value.
    """
    parts = (reader_key, account, *identity)
    if not identity or not all(
        isinstance(part, str) and part.strip() for part in parts
    ):
        raise StatementValidationError("Incomplete document identity")
    encoded = json.dumps(
        ["document-key-v1", *parts], ensure_ascii=False, separators=(",", ":")
    )
    return sha256(encoded.encode("utf-8")).hexdigest()
