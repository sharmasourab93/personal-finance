"""One-time, reviewed removal of exact SBI copies outside automated migrations.

Build a manifest from the pre-migration snapshot with preview(). Store it with
the encrypted backup. After 0008 use reconcile() inside a maintenance transaction
with ingestion paused. No SQS operations, financial values or credentials here.
"""

import json
from collections import Counter
from hashlib import sha256

from book_keeper.database_writer.aurora_writer import _parameters
from book_keeper.notifications import notification_records, statement_revision


class ReconciliationBlocked(RuntimeError):
    """Reconciliation must roll back on any difference from the review."""


def _query(client, tx, sql, **params):
    response = client.execute_statement(
        sql, transaction_id=tx, parameters=_parameters(**params)
    )
    return [
        [None if "isNull" in v else next(iter(v.values())) for v in row]
        for row in response["records"]
    ]


def _checksum(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


# The complete normalized row includes the locator. Two identical-looking
# payments at different positions within one statement are never collapsed.
_PAIRS = """
WITH matched AS (
    SELECT a.statement_uuid AS original, b.statement_uuid AS copy,
           a.statement_period_start, a.statement_period_end,
           a.s3_bucket, a.s3_key, a.s3_version_id,
           b.s3_key AS copy_key, b.s3_version_id AS copy_version
    FROM source.bookkeeper_tracker a
    JOIN source.bookkeeper_tracker b
      ON a.s3_bucket = b.s3_bucket
     AND lower(btrim(regexp_replace(a.s3_key, '^.*/', ''))) =
         lower(btrim(regexp_replace(b.s3_key, '^.*/', '')))
     AND (a.completed_at, a.statement_uuid) < (b.completed_at, b.statement_uuid)
     AND a.institution_code = b.institution_code
     AND a.statement_type = b.statement_type
     AND a.statement_period_start IS NOT DISTINCT FROM b.statement_period_start
     AND a.statement_period_end IS NOT DISTINCT FROM b.statement_period_end
     AND a.statement_metadata IS NOT DISTINCT FROM b.statement_metadata
    WHERE a.status = 'COMPLETED' AND a.institution_code = 'sbi_credit_card'
      AND {condition}
)
SELECT p.original::text, p.copy::text, p.statement_period_start::text,
       p.statement_period_end::text,
       encode(sha256(convert_to(to_jsonb(p)::text,'UTF8')), 'hex'),
       a.source_record_id, b.source_record_id, b.transaction_hash,
       encode(sha256(convert_to(to_jsonb(b)::text,'UTF8')), 'hex'),
       encode(sha256(convert_to(to_jsonb(a)::text,'UTF8')), 'hex'),
       (SELECT count(*) FROM source.source_tracker WHERE statement_uuid=p.original),
       (SELECT count(*) FROM source.source_tracker WHERE statement_uuid=p.copy)
FROM matched p
JOIN source.source_tracker a ON a.statement_uuid = p.original
JOIN source.source_tracker b ON b.statement_uuid = p.copy
  AND a.source_row_locator = b.source_row_locator
  AND a.raw_fields - 'source_uri' = b.raw_fields - 'source_uri'
  AND to_jsonb(a) - ARRAY['source_record_id','statement_uuid','ingested_at','raw_fields']
    = to_jsonb(b) - ARRAY['source_record_id','statement_uuid','ingested_at','raw_fields']
ORDER BY p.original, p.copy, b.source_record_id
"""


def preview(client, tx, *, migrated=False):
    """Return only exact, complete pairs. Check both sides independently."""
    # A pre-migration snapshot has no document_type and holds only statements.
    condition = (
        "a.document_type = 'STATEMENT' AND b.document_type = 'STATEMENT' "
        "AND b.status = 'DUPLICATE' AND b.duplicate_of = a.statement_uuid "
        "AND a.statement_fingerprint = b.statement_fingerprint"
        if migrated
        else "b.status = 'COMPLETED'"
    )
    rows = _query(client, tx, _PAIRS.format(condition=condition))
    counts = Counter((r[0], r[1]) for r in rows)
    if not counts or len({uid for pair in counts for uid in pair}) != 2 * len(
        counts
    ):
        raise ReconciliationBlocked("missing_or_ambiguous_pairs")
    records = []
    for (
        a,
        b,
        start,
        end,
        identity,
        keep,
        remove,
        posting,
        checksum,
        original,
        n,
        m,
    ) in rows:
        if n != m or n != counts[a, b] or not posting or keep == remove:
            raise ReconciliationBlocked("partial_or_unverified_pair")
        records.append(
            dict(
                original=a,
                copy=b,
                start=start,
                end=end,
                identity=identity,
                keep=keep,
                remove=remove,
                transaction_hash=posting,
                checksum=checksum,
                original_checksum=original,
            )
        )
    if len({r["remove"] for r in records}) != len(records):
        raise ReconciliationBlocked("repeated_record_id")
    return dict(
        database=list(client.database_identity),
        records=records,
        digest=_checksum([client.database_identity, records]),
    )


def reconcile(client, tx, manifest, *, expected_digest):
    """Caller must hold a verified backup and commit only after all checks."""
    client.execute_statement(
        "LOCK TABLE source.bookkeeper_tracker, source.source_tracker "
        "IN SHARE ROW EXCLUSIVE MODE NOWAIT",
        transaction_id=tx,
    )
    live = preview(client, tx, migrated=True)
    if live != manifest or live["digest"] != expected_digest:
        raise ReconciliationBlocked("manifest_changed")
    approved = live["records"]
    if sorted(Counter(r["copy"] for r in approved).values()) != [
        3,
        5,
        7,
        10,
        11,
    ]:
        raise ReconciliationBlocked("unexpected_sbi_scope")
    # Restrict deletion to the approved primary keys, UUIDs, hashes and links.
    removed = _query(
        client,
        tx,
        """
        DELETE FROM source.source_tracker AS r
        USING jsonb_to_recordset(CAST(:manifest AS jsonb)) AS m(
            remove bigint, copy uuid, original uuid, checksum text
        ), source.bookkeeper_tracker AS d
        WHERE r.source_record_id=m.remove AND r.statement_uuid=m.copy
          AND d.statement_uuid=m.copy AND d.status='DUPLICATE'
          AND d.duplicate_of=m.original
          AND encode(sha256(convert_to(to_jsonb(r)::text,'UTF8')), 'hex')=m.checksum
        RETURNING r.source_record_id
        """,
        manifest=json.dumps(approved),
    )
    if sorted(r[0] for r in removed) != sorted(r["remove"] for r in approved):
        raise ReconciliationBlocked("unexpected_removed_rows")
    remaining = _query(
        client,
        tx,
        """
        SELECT count(*) FROM source.source_tracker r
        JOIN jsonb_to_recordset(CAST(:manifest AS jsonb)) AS m(
            keep bigint, original uuid, original_checksum text
        ) ON r.source_record_id=m.keep AND r.statement_uuid=m.original
         AND encode(sha256(convert_to(to_jsonb(r)::text,'UTF8')), 'hex')=m.original_checksum
        UNION ALL
        SELECT count(*) FROM source.source_tracker r
        JOIN source.bookkeeper_tracker t USING (statement_uuid)
        WHERE t.status='DUPLICATE'
        """,
        manifest=json.dumps(approved),
    )
    if remaining != [[len(approved)], [0]]:
        raise ReconciliationBlocked("original_or_duplicate_count_changed")
    return len(removed)


def resolve_delivery(client, tx, *, queue, message_id, evidence, target):
    """Close a proven single-document receipt only after complete recovery.

    Use the original DLQ body and source queue attribute. An ambiguous or
    multi-document delivery must be investigated separately.
    """
    if evidence.get("source") != queue or not queue:
        raise ReconciliationBlocked("wrong_source_queue")
    records = notification_records(evidence["body"])
    if len(records) != 1:
        raise ReconciliationBlocked("expected_one_revision")
    revision = statement_revision(records[0])
    revisions = json.dumps(
        [
            dict(
                s3_bucket=revision.bucket,
                s3_key=revision.key,
                s3_version_id=revision.version_id,
            )
        ]
    )
    changed = _query(
        client,
        tx,
        """
        UPDATE source.bookkeeper_messages AS m
        SET processing_status = 'COMPLETED', completed_at = CURRENT_TIMESTAMP,
            error_code = NULL, raw_sqs = CAST(:body AS jsonb),
            statement_revisions = CAST(:revisions AS jsonb)
        FROM source.bookkeeper_tracker AS t
        WHERE m.sqs_message_id = :mid AND m.queue_arn = :queue
          AND m.processing_status = 'RETRYABLE_FAILED'
          AND m.validation_status = 'VALID' AND m.processing_token IS NULL
          AND m.error_code = 'extraction_failed'
          AND (m.raw_sqs IS NULL OR m.raw_sqs = CAST(:body AS jsonb))
          AND (m.statement_revisions IS NULL OR
               m.statement_revisions = CAST(:revisions AS jsonb))
          AND t.statement_uuid = CAST(:uid AS uuid)
          AND t.document_type = 'STATEMENT'
          AND t.s3_bucket = :bucket AND t.s3_key = :key
          AND t.s3_version_id = :version AND t.status = 'COMPLETED'
          AND t.institution_code = :reader AND t.duplicate_of IS NULL
          AND (SELECT count(*) FROM source.source_tracker r
               WHERE r.statement_uuid = t.statement_uuid) = :expected
        RETURNING m.sqs_message_id
        """,
        body=evidence["body"],
        revisions=revisions,
        mid=message_id,
        queue=queue,
        uid=str(target.uuid),
        bucket=revision.bucket,
        key=revision.key,
        version=revision.version_id,
        reader=target.reader,
        expected=target.count,
    )
    if changed != [[message_id]]:
        raise ReconciliationBlocked("receipt_not_confirmed")
