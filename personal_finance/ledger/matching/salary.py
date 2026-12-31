"""Find the bank credit of each payslip."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ledger.matching.pairs import unique_pairs
from ledger.models import Transaction

# From the end of the month that the salary is for.
DAYS_TO_SALARY = 10


@dataclass(frozen=True, slots=True)
class Payslip:
    key: str
    month: date
    net_pay: Decimal

    @property
    def paid_by(self) -> date:
        """When its credit must be in the bank."""
        return month_end(self.month) + timedelta(days=DAYS_TO_SALARY)


def month_end(month: date) -> date:
    return (month.replace(day=1) + timedelta(days=32)).replace(
        day=1
    ) - timedelta(days=1)


def match_salaries(
    payslips: Iterable[Payslip], credits: Iterable[Transaction]
) -> dict[str, Transaction]:
    """The net pay is equal to the paisa, so no text is needed."""
    by_amount = defaultdict(list)
    for row in credits:
        by_amount[row.amount].append(row)
    pairs = unique_pairs(
        {
            slip.key: [
                (row, days)
                for row in by_amount[slip.net_pay]
                if (
                    days := abs(
                        (row.transaction_date - month_end(slip.month)).days
                    )
                )
                <= DAYS_TO_SALARY
            ]
            for slip in payslips
        }
    )
    return {key: row for key, (row, _) in pairs.items()}
