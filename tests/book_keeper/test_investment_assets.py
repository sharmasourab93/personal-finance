from dataclasses import replace
from decimal import Decimal as D

import pytest

from book_keeper.investments.assets import UnitSummary
from book_keeper.statement_readers.exceptions import StatementValidationError

ROW = UnitSummary(
    D("1.000000000000001"), D("0.1"), D("0.09"), D("1.010000000000001")
)


@pytest.mark.parametrize("key", ["opening", "closing", "credits", "debits"])
def test_missing_does_not_mean_zero(key):
    assert replace(ROW, **{key: None}).reconcile() == "NOT_CHECKED"


def test_exact_units_are_checked():
    assert ROW.reconcile() == "MATCHED"


@pytest.mark.parametrize(
    "bad",
    [{"closing": D("1.01")}, {"credits": D("-1")}, {"opening": D("NaN")}],
)
def test_wrong_units_are_refused(bad):
    with pytest.raises(StatementValidationError):
        replace(ROW, **bad).reconcile()
