"""An in-memory stand-in for the RDS Data API and the `source` schema.

It answers each query by what the query does, not by its position in a list.
Tests can then check the saved state instead of the order of calls.

It cannot prove that the SQL is valid. It rejects unknown statements, missing
parameters and claim updates that lost their ownership or lease checks. The
duplicate rules below follow migration 0008 and must change with it.
"""

import json
import os
import re
from collections import Counter
from copy import deepcopy
from unittest.mock import Mock, patch

import boto3

from book_keeper.database_writer.aurora_client import AuroraClient

_OWNED = (
    "claim_token = CAST(:token AS uuid)",
    "status = 'IN_PROGRESS'",
    "lease_expires_at > clock_timestamp()",
)

# Start of the statement, operation, and the clauses that keep it safe.
_OPERATIONS = (
    (
        "INSERT INTO source.bookkeeper_messages",
        "receive_message",
        ("ON CONFLICT (sqs_message_id) DO UPDATE",),
    ),
    (
        "UPDATE source.bookkeeper_messages",
        "update_message",
        (
            "processing_token = CAST(:token AS uuid)",
            "processing_status = 'IN_PROGRESS'",
        ),
    ),
    (
        "INSERT INTO source.bookkeeper_tracker",
        "claim_statement",
        (
            "ON CONFLICT (s3_bucket, s3_key, s3_version_id) DO UPDATE",
            "statement.status NOT IN ('COMPLETED', 'DUPLICATE')",
            "statement.lease_expires_at <= clock_timestamp()",
        ),
    ),
    (
        "SELECT 1 FROM source.bookkeeper_tracker",
        "find_finished",
        ("status IN ('COMPLETED', 'DUPLICATE')",),
    ),
    ("SELECT source.prepare_statement(", "prepare_statement", ()),
    ("INSERT INTO source.source_tracker", "insert_rows", ()),
    (
        "UPDATE source.bookkeeper_tracker SET institution_code",
        "complete_statement",
        _OWNED,
    ),
    (
        "UPDATE source.bookkeeper_tracker SET status",
        "fail_statement",
        _OWNED,
    ),
)
_TRANSACTIONAL = {"prepare_statement", "insert_rows", "complete_statement"}


def _file_name(key):
    """Match the generated statement_file_name column."""
    return key.rsplit("/", 1)[-1].strip(" ").lower()


def _text(value):
    return {"records": [[{"stringValue": value}]]}


def _updated(count):
    return {"numberOfRecordsUpdated": count}


class FakeDatabase:
    """Hold messages, statements and rows, with working transactions."""

    def __init__(self):
        self.messages = {}
        self.statements = {}
        self.rows = []
        self.calls = Counter()
        self.commits = 0
        self.rollbacks = 0
        self._transaction = None
        self._snapshot = None
        self._faults = {}

    def connect(self) -> AuroraClient:
        """Return the real client, connected to this database."""
        session = Mock(spec=boto3.Session)
        session.client.return_value = self
        settings = dict(
            region="test",
            cluster_arn="cluster",
            database_name="database",
            secret_arn="secret",
        )
        with patch.dict(os.environ, AURORA_CONNECTION=json.dumps(settings)):
            return AuroraClient(session=session)

    def fail(self, operation, *, on_call=1, error=None, response=None):
        """Replace one future call, counted from now, with a failure."""
        self._faults[operation, self.calls[operation] + on_call] = (
            error,
            response,
        )

    def expire_leases(self):
        for statement in self.statements.values():
            statement["leased"] = False

    def statuses(self):
        return [item["status"] for item in self.statements.values()]

    # Operations of the RDS Data API client.

    def begin_transaction(self, *, resourceArn, secretArn, database):
        assert self._transaction is None, "Transactions cannot overlap"
        self.calls["begin"] += 1
        self._transaction = f"transaction-{self.calls['begin']}"
        self._snapshot = deepcopy((self.messages, self.statements, self.rows))
        return {"transactionId": self._transaction}

    def commit_transaction(self, *, resourceArn, secretArn, transactionId):
        self._finish(transactionId)
        self.commits += 1

    def rollback_transaction(self, *, resourceArn, secretArn, transactionId):
        self.messages, self.statements, self.rows = self._snapshot
        self._finish(transactionId)
        self.rollbacks += 1

    def execute_statement(
        self,
        *,
        resourceArn,
        secretArn,
        database,
        sql,
        parameters=(),
        transactionId=None,
    ):
        assert transactionId == self._transaction, "Wrong transaction"
        sql = " ".join(sql.split())
        operation = self._identify(sql)
        assert (
            operation not in _TRANSACTIONAL or transactionId
        ), f"{operation} must run in a transaction"

        values = {
            item["name"]: (
                None
                if "isNull" in item["value"]
                # Every other value is a single typed entry.
                else next(iter(item["value"].values()))
            )
            for item in parameters
        }
        placeholders = set(re.findall(r":([a-z_]+)", sql))
        assert placeholders == set(values), "Parameters do not match the SQL"

        self.calls[operation] += 1
        fault = self._faults.pop((operation, self.calls[operation]), None)
        if fault is not None:
            error, response = fault
            if error is not None:
                raise error
            return response
        if operation == "insert_rows":
            return self._insert_rows(sql, **values)
        return getattr(self, "_" + operation)(**values)

    # Behavior of each statement.

    @staticmethod
    def _identify(sql):
        if sql == "SELECT 1":
            return "probe"
        for prefix, operation, required in _OPERATIONS:
            if sql.startswith(prefix):
                for clause in required:
                    assert clause in sql, f"{operation} lost: {clause}"
                return operation
        raise AssertionError(f"Unexpected SQL: {sql[:80]}")

    def _finish(self, transaction):
        assert transaction == self._transaction, "Wrong transaction"
        self._transaction = self._snapshot = None

    @staticmethod
    def _probe():
        return {"records": [[{"longValue": 1}]]}

    def _receive_message(self, *, message_id, receive_count, body, token):
        message = self.messages.setdefault(
            message_id, {"body": None, "status": None, "revisions": None}
        )
        if message["body"] is None and body is not None:
            message["body"] = json.loads(body)
        message["receive_count"] = receive_count
        if message["status"] != "COMPLETED":
            message |= {
                "status": "IN_PROGRESS",
                "token": token,
                "error_code": None,
            }
        return _text(message["status"])

    def _update_message(
        self,
        *,
        message_id,
        token,
        status,
        validation_status,
        error_code,
        revisions,
    ):
        message = self.messages.get(message_id)
        if (
            message is None
            or message["token"] != token
            or message["status"] != "IN_PROGRESS"
        ):
            return _updated(0)
        message |= {"status": status, "error_code": error_code}
        if revisions is not None:
            message["revisions"] = json.loads(revisions)
        if validation_status is not None:
            message["validation_status"] = validation_status
        if status != "IN_PROGRESS":
            message["token"] = None
        return _updated(1)

    def _find(self, bucket, key, version_id):
        for statement_id, item in self.statements.items():
            if item["location"] == (bucket, key, version_id):
                return statement_id, item
        return None, None

    def _claim_statement(self, *, bucket, key, version_id, token):
        statement_id, item = self._find(bucket, key, version_id)
        if item is None:
            statement_id = f"statement-{len(self.statements) + 1}"
            item = {"location": (bucket, key, version_id), "attempts": 0}
            self.statements[statement_id] = item
        elif item["status"] in ("COMPLETED", "DUPLICATE") or (
            item["status"] == "IN_PROGRESS" and item["leased"]
        ):
            return {"records": []}
        item |= {"status": "IN_PROGRESS", "token": token, "leased": True}
        item |= {"attempts": item["attempts"] + 1, "error_code": None}
        return _text(statement_id)

    def _find_finished(self, *, bucket, key, version_id):
        _, item = self._find(bucket, key, version_id)
        finished = item and item["status"] in ("COMPLETED", "DUPLICATE")
        return self._probe() if finished else {"records": []}

    def _owned(self, statement_uuid, token):
        item = self.statements.get(statement_uuid)
        if (
            item
            and item["token"] == token
            and item["status"] == "IN_PROGRESS"
            and item["leased"]
        ):
            return item
        return None

    def _prepare_statement(
        self, *, statement_uuid, token, fingerprint, pdf, metadata
    ):
        candidate = self._owned(statement_uuid, token)
        if candidate is None:
            return _text("LOST")

        def same(field, value):
            return value is not None and original.get(field) == value

        bucket, key, _ = candidate["location"]
        name = _file_name(key)
        matches = []
        for original_id, original in self.statements.items():
            if original["status"] != "COMPLETED":
                continue
            if original["location"][0] != bucket:
                continue
            same_name = _file_name(original["location"][1]) == name
            if (
                same_name
                or same("fingerprint", fingerprint)
                or same("pdf", pdf)
            ):
                matches.append((not same_name, original_id))

        candidate |= {"fingerprint": fingerprint, "pdf": pdf}
        if not matches:
            return _text("INSERT")
        _, original_id = min(matches)
        original = self.statements[original_id]
        if not same("pdf", pdf) and not (
            same("fingerprint", fingerprint)
            and original["metadata"] == json.loads(metadata)
        ):
            return _text("CONFLICT")
        candidate |= {
            "status": "DUPLICATE",
            "duplicate_of": original_id,
            "token": None,
            "leased": False,
        }
        return _text("DUPLICATE")

    def _insert_rows(self, sql, *, statement_uuid, rows):
        columns = set(
            re.findall(
                r"(\w+) \w+(?:,|$)", re.search(r"AS row \((.+) \)", sql)[1]
            )
        )
        target = re.search(r"source_tracker \( (.+?) \)", sql)[1].split(", ")
        assert set(target) == columns | {"statement_uuid"}
        rows = json.loads(rows)
        saved = {
            (row["statement_uuid"], row["source_row_locator"])
            for row in self.rows
        }
        for row in rows:
            assert set(row) == columns, "Row fields do not match the SQL"
            identity = (statement_uuid, row["source_row_locator"])
            assert identity not in saved, "Row position is not unique"
            saved.add(identity)
            self.rows.append({"statement_uuid": statement_uuid, **row})
        return _updated(len(rows))

    def _complete_statement(
        self, *, statement_uuid, token, metadata, **fields
    ):
        item = self._owned(statement_uuid, token)
        if item is None:
            return _updated(0)
        item |= fields | {"metadata": json.loads(metadata)}
        item |= {"status": "COMPLETED", "token": None, "leased": False}
        return _updated(1)

    def _fail_statement(self, *, statement_uuid, token, status, error_code):
        item = self._owned(statement_uuid, token)
        if item is None:
            return _updated(0)
        item |= {"status": status, "error_code": error_code}
        item |= {"token": None, "leased": False}
        return _updated(1)
