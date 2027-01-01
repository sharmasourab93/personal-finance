"""An in-memory stand-in for the RDS Data API and the `source` schema.

It answers each query by what the query does, not by its position in a list.
Tests can then check the saved state instead of the order of calls.

It cannot prove that the SQL is valid. It rejects unknown statements, missing
parameters and claim updates that lost their ownership or lease checks. The
duplicate rules below follow migration 0014 and must change with it. Passbook
rows follow migration 0065, and alerts follow migrations 0009 and 0010.
"""

import json
import os
import re
from collections import Counter
from copy import deepcopy
from decimal import Decimal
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
            "statement.document_type = EXCLUDED.document_type",
            "statement.status NOT IN ('COMPLETED', 'DUPLICATE')",
            "statement.lease_expires_at <= clock_timestamp()",
        ),
    ),
    (
        "SELECT 1 FROM source.bookkeeper_tracker WHERE statement_uuid",
        "lock_notification",
        (*_OWNED, "document_type = 'NOTIFICATION'", "FOR UPDATE"),
    ),
    (
        "SELECT 1 FROM source.bookkeeper_tracker",
        "find_finished",
        (
            "status IN ('COMPLETED', 'DUPLICATE')",
            "document_type = :document_type",
        ),
    ),
    (
        "INSERT INTO source.transaction_notifications",
        "insert_notification",
        ("ON CONFLICT (message_key) DO NOTHING RETURNING",),
    ),
    (
        "SELECT CAST(saved.document_id AS text)",
        "compare_notification",
        ("saved.message_key = alert.message_key",),
    ),
    (
        "UPDATE source.bookkeeper_tracker SET status = :status, duplicate_of",
        "finish_notification",
        (*_OWNED, "document_type = 'NOTIFICATION'"),
    ),
    ("SELECT source.prepare_statement(", "prepare_statement", ()),
    ("SELECT source.add_passbook_rows(", "add_passbook_rows", ()),
    ("INSERT INTO source.trade_source_tracker", "insert_investment", ()),
    ("INSERT INTO source.charge_source_tracker", "insert_investment", ()),
    ("INSERT INTO source.asset_source_tracker", "insert_investment", ()),
    ("INSERT INTO source.pension_source_tracker", "insert_investment", ()),
    ("INSERT INTO source.salary_source_tracker", "insert_investment", ()),
    ("INSERT INTO source.us_transactions", "insert_investment", ()),
    ("INSERT INTO source.investment_source_tracker", "insert_orders", ()),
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
_TRANSACTIONAL = {
    "prepare_statement",
    "add_passbook_rows",
    "insert_orders",
    "insert_investment",
    "insert_rows",
    "complete_statement",
    "lock_notification",
    "insert_notification",
    "compare_notification",
    "finish_notification",
}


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
        self.orders = []
        self.investments = []
        self.provident = []
        self.notifications = {}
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
        self._snapshot = deepcopy(self._state())
        return {"transactionId": self._transaction}

    def commit_transaction(self, *, resourceArn, secretArn, transactionId):
        self._finish(transactionId)
        self.commits += 1

    def rollback_transaction(self, *, resourceArn, secretArn, transactionId):
        (
            self.messages,
            self.statements,
            self.rows,
            self.notifications,
            self.orders,
            self.investments,
            self.provident,
        ) = self._snapshot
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
        if operation in {
            "insert_rows",
            "insert_investment",
            "insert_notification",
            "compare_notification",
        }:
            return getattr(self, "_" + operation)(sql, **values)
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

    def _state(self):
        return (
            self.messages,
            self.statements,
            self.rows,
            self.notifications,
            self.orders,
            self.investments,
            self.provident,
        )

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

    def _claim_statement(
        self, *, bucket, key, version_id, document_type, token
    ):
        statement_id, item = self._find(bucket, key, version_id)
        if item is None:
            statement_id = f"statement-{len(self.statements) + 1}"
            item = {
                "location": (bucket, key, version_id),
                "document_type": document_type,
                "attempts": 0,
            }
            self.statements[statement_id] = item
        elif (
            item["document_type"] != document_type
            or item["status"] in ("COMPLETED", "DUPLICATE")
            or (item["status"] == "IN_PROGRESS" and item["leased"])
        ):
            return {"records": []}
        item |= {"status": "IN_PROGRESS", "token": token, "leased": True}
        item |= {"attempts": item["attempts"] + 1, "error_code": None}
        return _text(statement_id)

    def _find_finished(self, *, bucket, key, version_id, document_type):
        _, item = self._find(bucket, key, version_id)
        finished = (
            item
            and item["document_type"] == document_type
            and item["status"] in ("COMPLETED", "DUPLICATE")
        )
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
        self,
        *,
        statement_uuid,
        token,
        fingerprint,
        pdf,
        metadata,
        document_key=None,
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
            # A document key takes the place of the filename.
            if document_key is not None:
                same_identity = same("document_key", document_key)
            else:
                same_identity = (
                    original.get("document_key") is None
                    and _file_name(original["location"][1]) == name
                )
            if (
                same_identity
                or same("fingerprint", fingerprint)
                or same("pdf", pdf)
            ):
                matches.append((not same_identity, original_id))

        identities = {
            "fingerprint": fingerprint,
            "pdf": pdf,
            "document_key": document_key,
        }
        if not matches:
            candidate |= identities
            return _text("INSERT")
        _, original_id = min(matches)
        original = self.statements[original_id]
        if not same("pdf", pdf) and not (
            same("fingerprint", fingerprint)
            and original["metadata"] == json.loads(metadata)
        ):
            return _text("CONFLICT")
        candidate |= identities | {
            "status": "DUPLICATE",
            "duplicate_of": original_id,
            "token": None,
            "leased": False,
        }
        return _text("DUPLICATE")

    def _insert_investment(self, sql, *, statement_uuid, rows):
        owner = self.statements[statement_uuid]
        table = sql.split()[2]
        emailed = table == "source.us_transactions"
        kind = "INVESTMENT_EMAIL" if emailed else "STATEMENT"
        assert owner["document_type"] == kind and owner["leased"]
        assert owner["status"] == "IN_PROGRESS" and owner["document_key"]
        values = json.loads(rows)
        self.investments.extend(
            dict(row, table=table, statement_uuid=statement_uuid)
            for row in values
        )
        return _updated(len(values))

    def _add_passbook_rows(
        self, *, statement_uuid, member, year, printed_at, rows
    ):
        owner = self.statements[statement_uuid]
        assert owner["status"] == "IN_PROGRESS" and owner["leased"]
        mine = [
            row
            for row in self.provident
            if (row["member_group"], row["passbook_year"]) == (member, year)
        ]
        if any(row["member_group"] is None for row in self.provident) or any(
            row["credited_on"] is None for row in mine
        ):
            return _text("UNLINKED")

        def key(row):
            names = "kind", "wage_month", "credited_on", "share", "amount"
            return tuple(row[name] for name in names)

        printed = [
            {
                "kind": row["kind"],
                "wage_month": row["wage_month"],
                "credited_on": row["credited_on"],
                "share": share,
                "amount": Decimal(row[share]),
                "member_group": member,
                "passbook_year": year,
                "statement_uuid": statement_uuid,
                "source_row_locator": row["source_row_locator"],
            }
            for row in json.loads(rows)
            for share in ("employee", "employer")
            if Decimal(row[share])
        ]
        known = Counter(map(key, mine))
        missing = []
        for row in printed:
            if known[key(row)]:
                known[key(row)] -= 1
            else:
                missing.append(row)
        newer_exists = any(
            item["status"] == "COMPLETED"
            and item["metadata"].get("account_group") == member
            and item["metadata"].get("financial_year") == year
            and item["metadata"]["printed_at"] > printed_at
            for item in self.statements.values()
        )
        if missing if newer_exists else known.total():
            return _text("CONFLICT")
        self.provident.extend(missing)
        return _text("SAVED")

    def _insert_orders(self, *, statement_uuid, rows):
        owner = self.statements[statement_uuid]
        assert owner["document_type"] == "INVESTMENT_EMAIL" and owner["leased"]
        assert owner["status"] == "IN_PROGRESS" and owner["document_key"]
        values = json.loads(rows)
        self.orders.extend(
            dict(row, statement_uuid=statement_uuid) for row in values
        )
        return _updated(len(values))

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

    # Alerts are stored apart from statements and their rows.

    def _owned_notification(self, document_id, token):
        item = self._owned(document_id, token)
        if item and item["document_type"] == "NOTIFICATION":
            return item
        return None

    def _lock_notification(self, *, document_id, token):
        owned = self._owned_notification(document_id, token)
        return self._probe() if owned else {"records": []}

    @staticmethod
    def _alert(sql, notification):
        """Require the bound JSON to match the columns named in the SQL."""
        columns = re.search(r"AS alert \((.+?)\)", sql)[1]
        alert = json.loads(notification)
        assert set(alert) == set(re.findall(r"(\w+) \w+(?:,|$)", columns))
        return alert

    def _insert_notification(self, sql, *, document_id, notification):
        alert = self._alert(sql, notification)
        target = re.search(r"transaction_notifications \((.+?)\)", sql)[1]
        assert set(target.split(", ")) == set(alert) | {"document_id"}
        if alert["message_key"] in self.notifications:
            return {"records": []}
        assert all(
            saved["document_id"] != document_id
            for saved in self.notifications.values()
        ), "A revision owns at most one alert"
        self.notifications[alert["message_key"]] = {
            "document_id": document_id,
            "verification_status": "PROVISIONAL",
            **alert,
        }
        return _text("notification")

    def _compare_notification(self, sql, *, notification):
        alert = self._alert(sql, notification)
        saved = self.notifications.get(alert["message_key"])
        if saved is None:
            return {"records": []}
        compared = re.findall(
            r"saved\.(\w+) IS NOT DISTINCT FROM alert\.\1", sql
        )
        assert set(compared) == set(alert) - {"processed_at"}

        def value(row, name):
            if name in ("amount", "running_balance") and row[name]:
                return Decimal(row[name])
            return row[name]

        same = all(value(saved, n) == value(alert, n) for n in compared)
        return {
            "records": [
                [{"stringValue": saved["document_id"]}, {"booleanValue": same}]
            ]
        }

    def _finish_notification(
        self, *, document_id, token, status, duplicate_of
    ):
        item = self._owned_notification(document_id, token)
        if item is None:
            return _updated(0)
        assert (status == "DUPLICATE") == (duplicate_of is not None)
        bucket, key, _ = item["location"]
        assert status == "DUPLICATE" or not any(
            other["status"] == "COMPLETED"
            and other["location"][0] == bucket
            and _file_name(other["location"][1]) == _file_name(key)
            for other in self.statements.values()
        ), "Only one completed revision can hold a filename"
        item |= {"status": status, "duplicate_of": duplicate_of}
        item |= {"error_code": None, "token": None, "leased": False}
        return _updated(1)
