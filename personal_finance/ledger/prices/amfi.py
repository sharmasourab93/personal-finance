"""Read the official price history of funds from AMFI.

AMFI gives the prices of one fund house for at most 90 days in one file. For a
longer period it sends a web page instead, so every file is checked.
"""

from collections.abc import Iterable, Iterator, Set
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from itertools import pairwise
from urllib.parse import urlencode
from urllib.request import urlopen

from ledger.errors import LedgerError

_ADDRESS = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx"
_HEADER = (
    "Scheme Code;Scheme Name;Plan;Option;ISIN Div Payout/ISIN Growth;"
    "ISIN Div Reinvestment;Net Asset Value;Date"
)
_DAYS_PER_FILE = 90
# Funds have a price on each working day. Longer than this is not a holiday.
LONGEST_GAP = timedelta(days=10)

# The start of an ISIN names the fund house. The number is the one of AMFI.
_FUND_HOUSES = {
    "INF109K": 20,  # ICICI Prudential
    "INF179K": 9,  # HDFC
    "INF200K": 22,  # SBI
    "INF204K": 21,  # Nippon India
    "INF205K": 42,  # Invesco
    "INF247L": 55,  # Motilal Oswal
    "INF732E": 21,  # Nippon India, older funds
    "INF740K": 6,  # DSP
    "INF754K": 47,  # Edelweiss
    "INF769K": 45,  # Mirae Asset
    "INF879O": 64,  # PPFAS
    "INF917K": 37,  # HSBC
    "INF959L": 54,  # Navi
}


class PriceError(LedgerError):
    """A fixed code. The fund is apart, because logs must not name it."""

    def __init__(self, code: str, isin: str | None = None) -> None:
        super().__init__(code)
        self.isin = isin


@dataclass(frozen=True, slots=True)
class Period:
    """The days for which the prices of a fund are needed."""

    isin: str
    start: date
    end: date


@dataclass(frozen=True, slots=True)
class Price:
    isin: str
    price_date: date
    price: Decimal
    scheme_code: int


def fund_house(isin: str) -> int:
    try:
        return _FUND_HOUSES[isin[:7]]
    except KeyError:
        raise PriceError("fund_house_unknown", isin) from None


def fetch(periods: Iterable[Period]) -> list[Price]:
    """Download the prices of all periods, or fail when one is incomplete."""
    houses: dict[int, list[Period]] = {}
    for period in periods:
        houses.setdefault(fund_house(period.isin), []).append(period)
    prices: list[Price] = []
    for house, wanted in houses.items():
        found: dict[tuple[str, date], Price] = {}
        for start, end in split(
            min(period.start for period in wanted),
            max(period.end for period in wanted),
        ):
            # A fund that was sold long ago is not needed in later files.
            isins = {
                period.isin
                for period in wanted
                if period.start <= end and period.end >= start
            }
            if not isins:
                continue
            for price in parse(_download(house, start, end), isins):
                if not start <= price.price_date <= end:
                    raise PriceError("amfi_date_unexpected", price.isin)
                found[price.isin, price.price_date] = price
        for period in wanted:
            kept = [
                price
                for price in found.values()
                if price.isin == period.isin
                and period.start <= price.price_date <= period.end
            ]
            check_complete(period, kept)
            prices += kept
    return prices


def split(start: date, end: date) -> Iterator[tuple[date, date]]:
    """Divide a period into equal parts, so that none is only a weekend."""
    days = (end - start).days + 1
    files = -(-days // _DAYS_PER_FILE)
    for number in range(files):
        yield (
            start + timedelta(days=days * number // files),
            start + timedelta(days=days * (number + 1) // files - 1),
        )


def parse(text: str, isins: Set[str]) -> Iterator[Price]:
    """Read the rows of the wanted funds. Other rows are not checked."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != _HEADER:
        raise PriceError("amfi_file_unknown")
    seen: dict[tuple[str, date], Decimal] = {}
    for line in lines[1:]:
        isin = next((isin for isin in isins if isin in line), None)
        if isin is None:
            continue
        cells = [cell.strip() for cell in line.split(";")]
        if len(cells) != 8 or isin not in cells[4:6]:
            raise PriceError("amfi_row_unknown", isin)
        try:
            price = Price(
                isin,
                datetime.strptime(cells[7], "%d-%b-%Y").date(),
                Decimal(cells[6]),
                int(cells[0]),
            )
        except ValueError, InvalidOperation:
            raise PriceError("amfi_row_unknown", isin) from None
        if not price.price.is_finite() or price.price <= 0:
            raise PriceError("amfi_row_unknown", isin)
        key = (isin, price.price_date)
        if seen.setdefault(key, price.price) != price.price:
            raise PriceError("amfi_prices_differ", isin)
        yield price


def check_complete(period: Period, prices: Iterable[Price]) -> None:
    """Fail when days are missing. The first days are only a margin."""
    days = [
        period.start + LONGEST_GAP,
        *sorted(price.price_date for price in prices),
        period.end,
    ]
    if len(days) == 2 or any(
        later - earlier > LONGEST_GAP for earlier, later in pairwise(days)
    ):
        raise PriceError("prices_missing", period.isin)


def _download(house: int, start: date, end: date) -> str:
    query = urlencode(
        {
            "mf": house,
            "frmdt": start.strftime("%d-%b-%Y"),
            "todt": end.strftime("%d-%b-%Y"),
        }
    )
    try:
        with urlopen(f"{_ADDRESS}?{query}", timeout=180) as answer:
            # Only names of funds can have other characters.
            return answer.read().decode("utf-8", errors="replace")
    except OSError, HTTPException:
        raise PriceError("amfi_unavailable") from None
