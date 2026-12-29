from decimal import Decimal as D

import pytest

from book_keeper.investments.checks import check_sum
from book_keeper.statement_readers.exceptions import StatementValidationError


def test_exact_and_unavailable_checks():
    assert check_sum([], D(0)) == "NOT_CHECKED"
    assert check_sum([D(1)], None) == "NOT_CHECKED"
    assert (
        check_sum(
            [D("1E+36"), D("0.000000001")],
            D("1000000000000000000000000000000000000.000000001"),
        )
        == "MATCHED"
    )


@pytest.mark.parametrize("printed", [D(2), D("NaN"), D("Infinity")])
def test_a_different_or_invalid_total_is_refused(printed):
    with pytest.raises(StatementValidationError):
        check_sum([D(1)], printed)
