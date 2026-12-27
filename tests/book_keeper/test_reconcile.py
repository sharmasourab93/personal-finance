"""Guards for the one-off, backup-bound SBI reconciliation."""

import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from book_keeper.database_writer.aurora_client import AuroraClient
from book_keeper.reconcile import (
    ReconciliationBlocked,
    preview,
    reconcile,
    resolve_delivery,
)


def pairs():
    rows = []
    for group, n in enumerate([10, 5, 3, 7, 11]):
        for _ in range(n):
            i = len(rows)
            rows.append(
                [
                    f"a{group}",
                    f"b{group}",
                    "start",
                    "end",
                    "revision",
                    i,
                    i + 100,
                    "hash",
                    "copy checksum",
                    "keep checksum",
                    n,
                    n,
                ]
            )
    return rows


class ReconcileTests(TestCase):
    def setUp(self):
        self.client = Mock(
            spec=AuroraClient, database_identity=("dev", "book_keeper")
        )
        self.query = self.enterContext(patch("book_keeper.reconcile._query"))
        self.query.return_value = pairs()
        self.plan = preview(self.client, "tx")
        self.query.reset_mock()

    def apply(self):
        return reconcile(
            self.client, "tx", self.plan, expected_digest=self.plan["digest"]
        )

    def test_receipt_requires_original_queue_and_single_proven_revision(self):
        document = {
            "eventSource": "aws:s3",
            "eventName": "ObjectCreated:Put",
            "s3": {
                "bucket": {"name": "bucket"},
                "object": {"key": "test+copy.pdf", "versionId": "v1"},
            },
        }
        target = Mock(uuid="uuid", reader="sbi_bank_account", count=44)

        def finish(queue, records):
            resolve_delivery(
                self.client,
                "tx",
                queue="source",
                message_id="mid",
                evidence={
                    "source": queue,
                    "body": json.dumps({"Records": records}),
                },
                target=target,
            )

        for queue, records in [
            ("wrong", [document]),
            ("source", [document, document]),
        ]:
            with self.assertRaises(ReconciliationBlocked):
                finish(queue, records)
        self.query.assert_not_called()
        self.query.return_value = []
        with self.assertRaises(ReconciliationBlocked):
            finish("source", [document])
        self.query.return_value = [["mid"]]
        finish("source", [document])
        args = self.query.call_args.kwargs
        self.assertEqual(args["version"], "v1")
        self.assertEqual(args["key"], "test copy.pdf")
        self.assertEqual(args["expected"], 44)
        self.assertIn(
            "t.document_type = 'STATEMENT'", self.query.call_args.args[2]
        )

    def test_only_migrated_previews_filter_by_document_type(self):
        for migrated in (False, True):
            preview(self.client, "tx", migrated=migrated)
            sql = self.query.call_args.args[2]
            for alias in "ab":
                self.assertEqual(
                    f"{alias}.document_type = 'STATEMENT'" in sql, migrated
                )

    def test_retain_each_original_and_remove_only_reviewed_ids(self):
        self.query.side_effect = [
            pairs(),
            [[i + 100] for i in range(36)],
            [[36], [0]],
        ]
        self.assertEqual(self.apply(), 36)
        sql = self.query.call_args_list[1].args[2]
        for condition in (
            "r.source_record_id=m.remove",
            "r.statement_uuid=m.copy",
            "d.duplicate_of=m.original",
            "d.status='DUPLICATE'",
            "m.checksum",
        ):
            self.assertIn(condition, sql)
        self.assertTrue(
            all(call.args[1] == "tx" for call in self.query.call_args_list)
        )

    def test_incomplete_changed_or_unapproved_data_cannot_reach_delete(self):
        for change in (
            "missing",
            "checksum",
            "extra",
            "identity",
            "original",
            "database",
        ):
            rows = pairs()
            if change == "missing":
                rows.pop()
            elif change == "extra":
                rows.append(rows[-1])
            elif change == "database":
                self.client.database_identity = ("different", "book_keeper")
            else:
                rows[0][
                    {"checksum": 8, "identity": 4, "original": 9}[change]
                ] = "changed"
            self.query.reset_mock()
            self.query.return_value = rows
            with (
                self.subTest(change=change),
                self.assertRaises(ReconciliationBlocked),
            ):
                self.apply()
            self.assertEqual(self.query.call_count, 1)

    def test_review_is_independent_of_mutable_manifest(self):
        manifest = deepcopy(self.plan)
        manifest["records"][0]["remove"] = 9
        with self.assertRaises(ReconciliationBlocked):
            reconcile(
                self.client,
                "tx",
                manifest,
                expected_digest=self.plan["digest"],
            )
        self.assertEqual(self.query.call_count, 1)

    def test_count_mismatch_or_wrong_returned_ids_raises_before_commit(self):
        for count, remaining in [(35, 0), (36, 1), (36, 0)]:
            removed = [[i + 100] for i in range(count)]
            if remaining == 0 and count == 36:
                removed[0] = [999]
            self.query.side_effect = [pairs(), removed, [[36], [remaining]]]
            with self.assertRaises(ReconciliationBlocked):
                self.apply()
