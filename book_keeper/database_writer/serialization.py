"""Prepare exact JSON values and stable fingerprints before opening a transaction."""

import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)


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
    size = 0
    for index, row in enumerate(transactions, start=1):
        encoded = encode_source_row(index, row)
        row_size = len(encoded.encode("utf-8")) + 1
        if batch and (len(batch) == 100 or size + row_size > 256 * 1024):
            batches.append(batch)
            batch = []
            size = 0
        batch.append(encoded)
        size += row_size
    if batch:
        batches.append(batch)
    return batches


def encode_source_row(index: int, row: FinancialTransaction) -> str:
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
    return json.dumps(
        {
            "source_row_locator": str(index),
            "transaction_hash": sha256(
                fingerprint.encode("utf-8")
            ).hexdigest(),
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
