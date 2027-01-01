"""The official fund prices, with made-up files and without the network."""

from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from ledger import load_prices
from ledger.errors import LedgerError
from ledger.prices import amfi
from ledger.prices.amfi import Period, Price, PriceError
from ledger.storage.prices import PriceStore

FUND, OTHER = "INF204K00001", "INF204K00002"
FIRST = date(2026, 1, 1)


def file(*rows):
    return "\r\n".join((amfi._HEADER, "", "Example Mutual Fund", *rows))


def row(isin=FUND, day="05-Jan-2026", price="12.3456", code="1", second=""):
    return f"{code};Made up;Direct Plan;Growth;{isin};{second};{price};{day}"


def days(start, end, isin=FUND):
    """A file with a price on each working day."""
    return file(
        *(
            row(isin, day.strftime("%d-%b-%Y"))
            for day in (
                start + timedelta(number)
                for number in range((end - start).days + 1)
            )
            if day.weekday() < 5
        )
    )


def test_reads_only_the_wanted_fund():
    text = file(row(), row(OTHER, price="N.A."), row("-", second=FUND))
    assert (
        list(amfi.parse(text, {FUND}))
        == [Price(FUND, date(2026, 1, 5), Decimal("12.3456"), 1)] * 2
    )


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "amfi_file_unknown"),
        ("<!DOCTYPE html>", "amfi_file_unknown"),
        (file(row() + ";more"), "amfi_row_unknown"),
        (file(row(price="N.A.")), "amfi_row_unknown"),
        (file(row(price="0")), "amfi_row_unknown"),
        (file(row(price="NaN")), "amfi_row_unknown"),
        (file(row(day="2026-01-05")), "amfi_row_unknown"),
        (file(row("-") + FUND), "amfi_row_unknown"),
        (file(row(), row(price="12.3457")), "amfi_prices_differ"),
    ],
)
def test_refuses_what_it_does_not_know(text, code):
    with pytest.raises(PriceError, match=code):
        list(amfi.parse(text, {FUND}))


@pytest.mark.parametrize("length", [1, 11, 90, 91, 181, 1000])
def test_splits_a_period_without_a_gap(length):
    end = FIRST + timedelta(length - 1)
    parts = list(amfi.split(FIRST, end))
    assert parts[0][0] == FIRST and parts[-1][1] == end
    for (_, earlier), (later, _) in zip(parts, parts[1:]):
        assert later - earlier == timedelta(1)
    sizes = [(stop - start).days + 1 for start, stop in parts]
    assert max(sizes) <= 90 and max(sizes) - min(sizes) <= 1


def test_fetches_each_house_once_and_keeps_each_period():
    def download(house, start, end):
        assert house == 21
        calls.append((start, end))
        return days(start, end) + "\n" + days(start, end, OTHER)

    calls = []
    long = Period(FUND, FIRST, FIRST + timedelta(149))
    short = Period(OTHER, FIRST, FIRST + timedelta(20))
    with patch.object(amfi, "_download", download):
        prices = amfi.fetch([long, short])
    assert len(calls) == 2
    assert max(p.price_date for p in prices if p.isin == OTHER) <= short.end
    assert max(p.price_date for p in prices if p.isin == FUND) > short.end


def test_a_fund_with_missing_days_fails():
    period = Period(FUND, FIRST, FIRST + timedelta(40))
    for text in (
        file(),
        # Nothing at the start, in the middle or at the end.
        days(FIRST + timedelta(25), period.end),
        days(FIRST, FIRST + timedelta(12))
        + "\n"
        + days(FIRST + timedelta(30), period.end),
        days(FIRST, FIRST + timedelta(25)),
    ):
        with (
            patch.object(amfi, "_download", return_value=text),
            pytest.raises(PriceError, match="prices_missing") as caught,
        ):
            amfi.fetch([period])
        assert caught.value.isin == FUND


def test_refuses_a_day_that_was_not_asked_for():
    text = file(row(day="05-Jan-2020"))
    with (
        patch.object(amfi, "_download", return_value=text),
        pytest.raises(PriceError, match="amfi_date_unexpected"),
    ):
        amfi.fetch([Period(FUND, FIRST, FIRST + timedelta(20))])


def test_an_unknown_house_and_a_failed_download_stop():
    with pytest.raises(PriceError, match="fund_house_unknown"):
        amfi.fetch([Period("INF999X00001", FIRST, FIRST)])
    with (
        patch.object(amfi, "urlopen", side_effect=TimeoutError("private")),
        pytest.raises(PriceError, match="^amfi_unavailable$"),
    ):
        amfi.fetch([Period(FUND, FIRST, FIRST + timedelta(20))])


def needed(**values):
    database = MagicMock()
    database.rows.return_value = [
        {
            "isin": FUND,
            "first_day": "2026-02-01",
            "last_day": "2026-03-01",
            "is_held": False,
            "oldest": None,
            "newest": None,
        }
        | values
    ]
    return PriceStore(database).needed(date(2026, 6, 1))


def test_reads_only_the_days_that_are_missing():
    def period(start, end):
        return [Period(FUND, date(2026, *start), date(2026, *end))]

    assert needed() == period((1, 22), (3, 11))
    assert needed(is_held=True) == period((1, 22), (6, 1))
    stored = {"oldest": "2026-01-22", "newest": "2026-05-20"}
    assert needed(**stored) == []
    assert needed(is_held=True, **stored) == period((5, 10), (6, 1))
    # An older trade was added later, so everything is read again.
    older = stored | {"first_day": "2025-12-01"}
    assert needed(**older)[0].start == date(2025, 11, 21)


@pytest.mark.parametrize(
    ("arguments", "mode"), [([], "rehearsal"), (["--save"], "transaction")]
)
def test_saves_only_when_asked(arguments, mode, capsys):
    database, store = MagicMock(), MagicMock()
    getattr(database, mode).return_value = nullcontext()
    store.needed.return_value = [Period(FUND, FIRST, FIRST)]
    store.save.return_value = 3
    with (
        patch.object(load_prices, "AuroraClient"),
        patch.object(load_prices, "Database", return_value=database),
        patch.object(load_prices, "PriceStore", return_value=store),
        patch.object(load_prices, "fetch", return_value=[1, 2, 3]),
    ):
        assert load_prices.main(arguments) == 0
    assert [call[0] for call in database.method_calls] == [mode]
    said = "Nothing was saved" in capsys.readouterr().out
    assert said == (mode == "rehearsal")


def test_an_incomplete_download_saves_nothing(capsys):
    store = MagicMock()
    store.needed.return_value = []
    with (
        patch.object(load_prices, "AuroraClient"),
        patch.object(load_prices, "PriceStore", return_value=store),
        patch.object(
            load_prices,
            "fetch",
            side_effect=PriceError("prices_missing", FUND),
        ),
    ):
        assert load_prices.main(["--save"]) == 1
    store.save.assert_not_called()
    assert f"prices_missing ({FUND})" in capsys.readouterr().out


def test_a_different_stored_price_stops():
    database = MagicMock()
    database.change_many.return_value = 0
    database.rows.return_value = [{"isin": FUND}]
    with pytest.raises(LedgerError, match="stored_price_differs"):
        PriceStore(database).save([Price(FUND, FIRST, Decimal(1), 1)])
