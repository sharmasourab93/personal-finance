"""Recover a reviewed statement revision without consuming or fabricating SQS.

From the repository root with AWS credentials and AURORA_CONNECTION configured:
    python -m book_keeper.recover --dry-run --statement UUID READER ROWS

Repeat --statement for multiple previews. After review and migration 0008,
--apply REVIEW_TOKEN accepts exactly one target. Requires migration 0009, and
rejects email notifications. Never log PDF or SQL payloads.
"""

import argparse
import json
import re
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.database_writer.aurora_writer import AuroraWriter, _parameters
from book_keeper.database_writer.serialization import (
    result_fingerprint,
    source_batches,
    statement_fields,
)
from book_keeper.ingestion_models import StatementClaim, StatementRevision
from book_keeper.statement_readers.api import build_default_service
from book_keeper.statement_readers.statement_extraction_service import (
    StatementExtractionService,
)


class RecoveryBlocked(RuntimeError):
    """Only fixed reason codes are safe to print."""


@dataclass(frozen=True)
class Target:
    uuid: UUID
    reader: str
    count: int

    def __post_init__(self):
        if self.count <= 0 or not re.fullmatch("[a-z0-9_]+", self.reader):
            raise ValueError("invalid recovery target")


def _one(client, tx, sql, **values):
    response = client.execute_statement(
        sql, parameters=_parameters(**values), transaction_id=tx
    )
    records = response["records"]
    if len(records) != 1:
        raise RecoveryBlocked("expected_one_record")
    return tuple(
        None if "isNull" in field else next(iter(field.values()))
        for field in records[0]
    )


def _require_cash_only(client, tx, uid):
    """Check future child tables on preview and again under the write lock."""
    present = _one(
        client,
        tx,
        """
        SELECT to_regclass('source.investment_source_tracker') IS NOT NULL,
               to_regclass('source.asset_source_tracker') IS NOT NULL,
               to_regclass('source.trade_source_tracker') IS NOT NULL,
               to_regclass('source.charge_source_tracker') IS NOT NULL,
               to_regclass('source.pension_source_tracker') IS NOT NULL,
               to_regclass('source.salary_source_tracker') IS NOT NULL,
               to_regclass('source.us_transactions') IS NOT NULL
    """,
    )
    for table, exists in zip(
        (
            "investment_source_tracker",
            "asset_source_tracker",
            "trade_source_tracker",
            "charge_source_tracker",
            "pension_source_tracker",
            "salary_source_tracker",
            "us_transactions",
        ),
        present,
        strict=True,
    ):
        if exists:
            (found,) = _one(
                client,
                tx,
                f"SELECT EXISTS (SELECT 1 FROM source.{table} WHERE statement_uuid=CAST(:uid AS uuid))",
                uid=uid,
            )
            if found:
                raise RecoveryBlocked("investment_rows_present")


def _lookup(client, tx, uid):
    (
        bucket,
        key,
        version,
        status,
        updated,
        rows,
        collision,
        ready,
        readonly,
        document_type,
    ) = _one(
        client,
        tx,
        """
        SELECT t.s3_bucket, t.s3_key, t.s3_version_id, t.status,
               t.updated_at::text,
               (SELECT count(*) FROM source.source_tracker r
                 WHERE r.statement_uuid = t.statement_uuid),
               EXISTS (SELECT 1 FROM source.bookkeeper_tracker b
                       WHERE b.status = 'COMPLETED' AND b.s3_bucket = t.s3_bucket
                       AND lower(btrim(regexp_replace(b.s3_key, '^.*/', ''))) =
                           lower(btrim(regexp_replace(t.s3_key, '^.*/', '')))),
               to_regprocedure(
                 'source.prepare_statement(uuid,uuid,text,text,jsonb)'
               ) IS NOT NULL
               AND EXISTS (SELECT 1 FROM pg_trigger
                           WHERE tgrelid = 'source.source_tracker'::regclass
                             AND tgname = 'source_statement_guard'
                             AND tgenabled IN ('O', 'A'))
               AND to_regclass('source.bookkeeper_active_fingerprint') IS NOT NULL
               AND to_regclass('source.bookkeeper_active_pdf') IS NOT NULL
               AND to_regclass('source.bookkeeper_active_filename') IS NOT NULL,
               current_setting('transaction_read_only'),
               t.document_type
        FROM source.bookkeeper_tracker t
        WHERE t.statement_uuid = CAST(:uid AS uuid)
        """,
        uid=uid,
    )
    if readonly != "on":
        raise RecoveryBlocked("read_only_required")
    if document_type != "STATEMENT":
        raise RecoveryBlocked("not_a_statement")
    if status != "RETRYABLE_FAILED" or rows != 0:
        raise RecoveryBlocked("not_empty_retryable_failure")
    if collision:
        raise RecoveryBlocked("completed_filename_conflict")
    if (
        not bucket
        or not key
        or key.startswith("/")
        or "?" in key
        or "#" in key
        or not version
        or version.strip().lower() in ("", "null")
    ):
        raise RecoveryBlocked("invalid_versioned_object")
    _require_cash_only(client, tx, uid)
    return StatementRevision(bucket, key, version), updated, ready


def _check_overlap(client, tx, batches):
    for batch in batches:
        (overlap,) = _one(
            client,
            tx,
            """
            SELECT count(*) FROM source.source_tracker
            WHERE transaction_hash IN (
                SELECT item->>'transaction_hash'
                FROM jsonb_array_elements(CAST(:rows AS jsonb)) AS item
            )
            """,
            rows="[" + ",".join(batch) + "]",
        )
        if overlap != 0:
            raise RecoveryBlocked("existing_transaction_overlap")


def _verify_saved(client, tx, uid, batches, fingerprint, pdf):
    """Check the exact row at each locator, including repeated hashes."""
    (count,) = _one(
        client,
        tx,
        """
        SELECT count(*) FROM source.source_tracker r
        JOIN source.bookkeeper_tracker t USING (statement_uuid)
        WHERE t.statement_uuid = CAST(:uid AS uuid)
          AND t.status = 'COMPLETED' AND t.duplicate_of IS NULL
          AND t.statement_fingerprint = :fingerprint AND t.pdf_sha256 = :pdf
        """,
        uid=uid,
        fingerprint=fingerprint,
        pdf=pdf,
    )
    if count != sum(map(len, batches)):
        raise RecoveryBlocked("saved_count_mismatch")
    for batch in batches:
        (matched,) = _one(
            client,
            tx,
            """
            SELECT count(*) FROM source.source_tracker r
            JOIN jsonb_array_elements(CAST(:rows AS jsonb)) AS item
              ON r.source_row_locator = item->>'source_row_locator'
             AND r.transaction_hash = item->>'transaction_hash'
             AND r.raw_fields = item->'raw_fields'
             AND r.amount = CAST(item->>'amount' AS numeric)
             AND r.transaction_date = CAST(item->>'transaction_date' AS date)
             AND r.direction = item->>'direction'
             AND r.currency = item->>'currency'
             AND r.description = item->>'description'
            WHERE r.statement_uuid = CAST(:uid AS uuid)
            """,
            uid=uid,
            rows="[" + ",".join(batch) + "]",
        )
        if matched != len(batch):
            raise RecoveryBlocked("saved_content_mismatch")


def recover(
    client: AuroraClient,
    reader: StatementExtractionService,
    target: Target,
    *,
    apply_token: str | None = None,
) -> dict:
    """Preview in a read-only snapshot. An explicit reviewed apply is atomic."""
    uid = str(target.uuid)
    with client.transaction(read_only=True) as tx:
        revision, updated, ready = _lookup(client, tx, uid)
        result = reader.extract_statement(
            revision.location, version_id=revision.version_id
        )
        if (
            result.reader_key != target.reader
            or len(result.transactions) != target.count
        ):
            raise RecoveryBlocked("unexpected_reader_or_count")
        if result.document_key is not None:
            raise RecoveryBlocked("investment_recovery_unsupported")
        if not result.pdf_sha256 or result.source_uri != revision.location:
            raise RecoveryBlocked("unverified_source")
        batches = source_batches(result.transactions)
        fingerprint = result_fingerprint(result)
        _check_overlap(client, tx, batches)
        review = [
            client.database_identity,
            uid,
            updated,
            revision.location,
            revision.version_id,
            result.pdf_sha256,
            statement_fields(result),
            batches,
        ]
        token = sha256(json.dumps(review, sort_keys=True).encode()).hexdigest()

    if apply_token is not None:
        if token != apply_token:
            raise RecoveryBlocked("review_changed")
        if not ready:
            raise RecoveryBlocked("migration_0008_required")
        claim = StatementClaim(uid, str(uuid4()))
        with client.transaction() as tx:
            # Never upsert a new UUID. Keep the claim, writes and verification
            # in one transaction so any failure restores the prior state.
            response = client.execute_statement(
                """
                UPDATE source.bookkeeper_tracker AS t
                SET status = 'IN_PROGRESS', claim_token = CAST(:token AS uuid),
                    lease_expires_at = CURRENT_TIMESTAMP + INTERVAL '3 minutes',
                    updated_at = CURRENT_TIMESTAMP, error_code = NULL,
                    attempt_count = attempt_count + 1
                WHERE statement_uuid = CAST(:uid AS uuid)
                  AND document_type = 'STATEMENT'
                  AND status = 'RETRYABLE_FAILED' AND updated_at::text = :updated
                  AND s3_bucket = :bucket AND s3_key = :key AND s3_version_id = :version
                  AND NOT EXISTS (SELECT 1 FROM source.source_tracker r
                                  WHERE r.statement_uuid = t.statement_uuid)
                """,
                parameters=_parameters(
                    token=claim.token,
                    uid=uid,
                    updated=updated,
                    bucket=revision.bucket,
                    key=revision.key,
                    version=revision.version_id,
                ),
                transaction_id=tx,
            )
            if response.get("numberOfRecordsUpdated") != 1:
                raise RecoveryBlocked("claim_changed")
            _require_cash_only(client, tx, uid)
            _check_overlap(client, tx, batches)
            if not AuroraWriter(client).save_statement(
                claim, result, transaction_id=tx
            ):
                raise RecoveryBlocked("duplicate_statement")
            _verify_saved(
                client, tx, uid, batches, fingerprint, result.pdf_sha256
            )

    dates = [row.transaction_date for row in result.transactions]
    hashes = {
        json.loads(item)["transaction_hash"]
        for batch in batches
        for item in batch
    }
    return dict(
        mode="dry-run" if apply_token is None else "applied",
        statement_uuid=uid,
        reader=target.reader,
        rows=len(dates),
        distinct_hashes=len(hashes),
        existing_overlap=0,
        first_date=min(dates).isoformat(),
        last_date=max(dates).isoformat(),
        migration_0008_ready=ready,
        review_token=token,
    )


def main(argv=None, *, client=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--statement",
        action="append",
        required=True,
        nargs=3,
        metavar=("UUID", "READER", "ROWS"),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="Default, read-only"
    )
    mode.add_argument("--apply", metavar="REVIEW_TOKEN")
    args = parser.parse_args(argv)
    try:
        targets = [
            Target(UUID(uid), reader, int(count))
            for uid, reader, count in args.statement
        ]
    except ValueError:
        parser.error("Expected a UUID, reader key and positive row count")
    if len({t.uuid for t in targets}) != len(targets):
        parser.error("Repeated statement UUID")
    if args.apply is not None and (
        len(targets) != 1 or not re.fullmatch("[a-f0-9]{64}", args.apply)
    ):
        parser.error("Apply requires one target and its full review token")
    try:
        client = client or AuroraClient()
        reader = build_default_service()
    except Exception as error:
        print(json.dumps(dict(error=type(error).__name__)))
        return 1
    failed = False
    for target in targets:
        try:
            report = recover(client, reader, target, apply_token=args.apply)
        except Exception as error:
            failed = True
            report = dict(
                statement_uuid=str(target.uuid),
                error=(
                    str(error)
                    if isinstance(error, RecoveryBlocked)
                    else type(error).__name__
                ),
            )
        print(json.dumps(report))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
