"""Prepare exact JSON values and stable fingerprints before opening a transaction."""

import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)

_MAX_BATCH_BYTES = 256 * 1024
_MAX_BATCH_ROWS = 100


def statement_fields(result: StatementResult) -> dict[str, str | None]:
    """Keep a missing statement period distinct from transaction dates."""
    start, end = result.metadata.get("statement_period") or (None, None)
    return {
        "institution_code": result.reader_key,
        "statement_type": result.source_type,
        "period_start": start,
        "period_end": end,
        "metadata": json.dumps(
            result.metadata, default=_encode_exact_value, allow_nan=False
        ),
    }


def source_batches(
    transactions: list[FinancialTransaction],
) -> list[list[str]]:
    """Bound request sizes while preparing data before the transaction opens."""
    batches = []
    batch: list[str] = []
    size = 2  # Opening and closing JSON array brackets.
    for index, row in enumerate(transactions, start=1):
        encoded = encode_source_row(index, row)
        row_size = len(encoded.encode("utf-8"))
        if row_size + 2 > _MAX_BATCH_BYTES:
            raise StatementValidationError(
                "Serialized transaction exceeds the source batch size limit"
            )
        if batch and (
            len(batch) == _MAX_BATCH_ROWS
            or size + 1 + row_size > _MAX_BATCH_BYTES
        ):
            batches.append(batch)
            batch = []
            size = 2
        size += row_size + (1 if batch else 0)  # Comma between rows.
        batch.append(encoded)
    if batch:
        batches.append(batch)
    return batches


def transaction_hash(row: FinancialTransaction) -> str:
    """The existing transaction fingerprint is intentionally non-unique."""
    amount = format(row.amount, "f")
    canonical_amount = (
        amount.rstrip("0").rstrip(".") if "." in amount else amount
    )
    fingerprint = json.dumps(
        [
            row.institution_key,
            row.account_identifier,
            row.transaction_date.isoformat(),
            row.currency,
            row.direction,
            canonical_amount,
            " ".join(row.description.casefold().split()),
            row.reference_number,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return sha256(fingerprint.encode("utf-8")).hexdigest()


def statement_fingerprint(rows: list[FinancialTransaction]) -> str | None:
    """Match the migration's ordered digest without removing repeated rows."""
    if not rows:
        return None
    digest = sha256()
    for row in rows:
        # Preserve corrections to fields outside the transaction hash.
        values = (
            transaction_hash(row),
            row.posted_date,
            row.reward_points,
            row.metadata.get("balance"),
            row.metadata.get("value_date"),
            row.metadata.get("transaction_time"),
        )
        line = "|".join("" if v is None else str(v) for v in values)
        digest.update((line + "\n").encode("utf-8"))
    return digest.hexdigest()


def encode_source_row(index: int, row: FinancialTransaction) -> str:
    return json.dumps(
        {
            "source_row_locator": str(index),
            "transaction_hash": transaction_hash(row),
            "transaction_date": row.transaction_date,
            "posted_date": row.posted_date,
            "description": row.description,
            "direction": row.direction,
            "amount": row.amount,
            "currency": row.currency,
            "reward_points": row.reward_points,
            "institution_code": row.institution_key,
            "statement_type": row.source_type,
            "account_reference": row.account_identifier,
            "reference_number": row.reference_number,
            "running_balance": row.metadata.get("balance"),
            "value_date": row.metadata.get("value_date"),
            "transaction_time": row.metadata.get("transaction_time"),
            "source_page_number": row.metadata.get("page_number"),
            "raw_fields": asdict(row),
        },
        default=_encode_exact_value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _encode_exact_value(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("Unsupported value in the extracted transaction")
