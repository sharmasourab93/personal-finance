from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from book_keeper.database_writer.serialization import result_fingerprint
from book_keeper.investments.funds import FundsLedgerBuilder
from book_keeper.statement_readers.exceptions import (
    RunningBalanceError,
    StatementValidationError,
)


def builder(day=1, account="synthetic"):
    context = SimpleNamespace(
        statement_input=SimpleNamespace(source_uri="fixture")
    )
    return FundsLedgerBuilder(
        context,
        "test-reader",
        "synthetic",
        account,
        (date(2026, 1, day), date(2026, 1, day + 5)),
    )


def test_empty_ledger_can_be_grouped_without_transactions():
    results = []
    for day in [1, 8]:
        b = builder(day)
        b.opening(Decimal("1"))
        results.append(b.finish(Decimal("1")))
    a, b = results
    assert a.metadata["validated_empty"]
    assert a.document_key != b.document_key
    assert a.metadata["account_group"] == b.metadata["account_group"]
    assert result_fingerprint(a) != result_fingerprint(b)


def test_ledger_keeps_reported_fields_and_checks_running_balance():
    b = builder()
    b.opening(Decimal(2))
    args = (date(2026, 1, 2), "synthetic", Decimal("1.25"), Decimal(0))
    with pytest.raises(RunningBalanceError):
        b.add(*args, Decimal("1"), 1)
    b.add(
        *args,
        Decimal(".75"),
        1,
        raw_fields={"segment": "synthetic", "voucher": None},
    )
    result = b.finish(Decimal(".75"), debit_total=Decimal("1.25"))
    assert (
        result.source_type
        == result.transactions[0].source_type
        == "broker_ledger"
    )
    assert (
        result.transactions[0].metadata["reported_fields"]["voucher"] is None
    )


def test_missing_account_is_never_guessed():
    with pytest.raises(StatementValidationError):
        builder(account="")
