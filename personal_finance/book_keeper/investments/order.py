"""One reported fund order, with its original cells in document order."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True, repr=False)
class FundOrder:
    report_type: str
    received_at: datetime
    fund: str
    units: Decimal
    nav: Decimal
    amount: Decimal
    raw_cells: tuple[str, ...]
    transaction_date: date | None = None
    folio: str | None = None
    settlement_type: str | None = None
    stamp_duty: Decimal | None = None
    exit_load: Decimal | None = None
    stt: Decimal | None = None
