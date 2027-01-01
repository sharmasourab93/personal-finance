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


def order_batches(result: StatementResult):
    """Keep repeated orders and number positions across Data API requests."""
    yield from record_batches(result.orders)


def record_batches(records):
    """Bound each request and assign a position independent of batch size."""
    batch = []
    size = 2
    for index, order in enumerate(records, 1):
        encoded = json.dumps(
            {"source_row_locator": str(index), **asdict(order)},
            default=_encode_exact_value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        length = len(encoded.encode())
        if length + 2 > _MAX_BATCH_BYTES:
            raise StatementValidationError("Order exceeds batch size")
        if batch and (
            len(batch) >= _MAX_BATCH_ROWS
            or size + 1 + length > _MAX_BATCH_BYTES
        ):
            yield batch
            batch = []
            size = 2
        size += length + int(bool(batch))
        batch.append(encoded)
    if batch:
        yield batch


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


def result_fingerprint(result: StatementResult) -> str | None:
    """Fingerprint a statement, covering every field if it has a key.

    The original fingerprint ignores fields such as segment and voucher, and
    is empty without rows. Stored statements depend on it, so only documents
    with a key use this version. Only the file location is left out.
    """
    if result.source_type == "pension_statement":
        return _family_fingerprint(result, "pension-v1", "pensions")
    if result.source_type == "salary_slip":
        return _family_fingerprint(result, "salary-v1", "salaries")
    if result.source_type.startswith("vested_"):
        return _family_fingerprint(result, "vested-v1", "us_transactions")
    if result.source_type == "epf_passbook":
        return _family_fingerprint(result, "passbook-v1", "passbook_entries")
    if (
        result.pensions
        or result.salaries
        or result.us_transactions
        or result.passbook_entries
    ):
        raise StatementValidationError("Invalid document result")
    if (
        result.trades
        or result.charges
        or result.assets
        or result.source_type in {"contract_note", "cas"}
    ):
        contract = (
            result.source_type == "contract_note"
            and result.trades
            and result.charges
            and not result.assets
        )
        cas = (
            result.source_type == "cas"
            and result.assets
            and not result.trades
            and not result.charges
        )
        if (
            not (contract or cas)
            or result.transactions
            or result.orders
            or not result.document_key
        ):
            raise StatementValidationError("Invalid investment PDF result")
        content = json.dumps(
            [
                "investment-pdf-v1",
                result.document_key,
                result.reader_key,
                result.source_type,
                result.account_identifier,
                result.metadata,
                *[
                    [asdict(row) for row in rows]
                    for rows in (result.trades, result.charges, result.assets)
                ],
            ],
            default=_encode_exact_value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256(content.encode()).hexdigest()
    if result.orders:
        if (
            not result.document_key
            or result.transactions
            or result.pdf_sha256
            or result.source_type not in {"coin_allotment", "coin_redemption"}
            or any(
                "coin_" + row.report_type != result.source_type
                for row in result.orders
            )
        ):
            raise StatementValidationError("Invalid investment email result")
        content = json.dumps(
            [
                "coin-v1",
                result.document_key,
                result.reader_key,
                result.source_type,
                result.metadata,
                [asdict(row) for row in result.orders],
            ],
            default=_encode_exact_value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256(content.encode()).hexdigest()
    if result.source_type.startswith("coin_"):
        raise StatementValidationError("Empty investment email")
    if result.document_key is None:
        return statement_fingerprint(result.transactions)
    rows = []
    for index, row in enumerate(result.transactions, start=1):
        fields = json.loads(encode_source_row(index, row))
        del fields["raw_fields"]["source_uri"]
        rows.append(fields)
    content = json.dumps(
        [
            "investment-v1",
            result.document_key,
            result.reader_key,
            result.source_type,
            result.account_identifier,
            result.metadata,
            rows,
        ],
        default=_encode_exact_value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return sha256(content.encode("utf-8")).hexdigest()


def _family_fingerprint(
    result: StatementResult, version: str, family: str
) -> str:
    """Cover every field of a one-table document except its file location."""
    rows = getattr(result, family)
    others = {
        "transactions",
        "orders",
        "trades",
        "charges",
        "assets",
        "pensions",
        "salaries",
        "us_transactions",
        "passbook_entries",
    } - {family}
    if (
        not rows
        or not result.document_key
        or any(getattr(result, name) for name in others)
    ):
        raise StatementValidationError("Invalid document result")
    content = json.dumps(
        [
            version,
            result.document_key,
            result.reader_key,
            result.source_type,
            result.account_identifier,
            result.metadata,
            [asdict(row) for row in rows],
        ],
        default=_encode_exact_value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(content.encode()).hexdigest()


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
