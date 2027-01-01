"""Read the reviewed investment email shapes from versioned exports."""

import json
import re
from datetime import datetime
from decimal import Decimal

from book_keeper.ingestion_models import StatementRevision
from book_keeper.investments.order import FundOrder
from book_keeper.investments.vested import read_transactions
from book_keeper.notification_readers.models import UnsupportedNotificationPath
from book_keeper.statement_readers.exceptions import StatementValidationError
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.storage.s3_document_store import (
    S3DocumentStore,
)
from book_keeper.statement_readers.utils.document_identity import document_key

_FUND_AMOUNT = ["Fund", "Amount"]
_HEADERS = {
    "allotment": [_FUND_AMOUNT],
    "redemption": [
        _FUND_AMOUNT,
        [
            "Fund",
            "Settl. type*",
            "Units",
            "Nav",
            "Amount",
            "Exit Load",
            "STT",
        ],
    ],
}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
# Large amounts can be printed as 1.5e+06, which may have lost digits.
_MONEY = rf"{_NUMBER}(?:e\+[0-9]{{2}})?"
_DETAIL = re.compile(
    rf"Folio no\.:\s*([0-9]*(?:/[0-9]+)?)\s*,\s*NAV:\s*₹({_NUMBER})\s+"
    rf"Stamp Duty:\s*₹({_NUMBER})"
)
_AMOUNT = re.compile(rf"₹({_MONEY})\n({_NUMBER}) units")
# A redemption can leave out the rupee sign of the NAV and the word "units".
_REDEMPTION_DETAIL = re.compile(rf"NAV:\s*₹?({_NUMBER})")
_REDEMPTION_AMOUNT = re.compile(rf"₹({_MONEY})\n({_NUMBER})(?: units)?")


def _require(condition):
    if not condition:
        raise StatementValidationError("Invalid investment email")


def _money(text):
    """Return the printed value as a plain decimal, without an exponent."""
    return Decimal(format(Decimal(text), "f"))


def _order(family, received, headers, cells):
    _require(
        isinstance(cells, list)
        and len(cells) == len(headers)
        and all(isinstance(v, str) and "\x00" not in v for v in cells)
    )
    if family == "allotment":
        title, sep, detail = cells[0].partition("\n")
        fields = _DETAIL.fullmatch(detail)
        amount = _AMOUNT.fullmatch(cells[1])
        _require(title.strip() and sep and fields and amount)
        result = FundOrder(
            family,
            received,
            title,
            Decimal(amount[2]),
            Decimal(fields[2]),
            _money(amount[1]),
            tuple(cells),
            folio=fields[1] or None,
            stamp_duty=Decimal(fields[3]),
        )
    elif headers == _FUND_AMOUNT:
        title, sep, detail = cells[0].partition("\n")
        nav = _REDEMPTION_DETAIL.fullmatch(detail)
        amount = _REDEMPTION_AMOUNT.fullmatch(cells[1])
        _require(title.strip() and sep and nav and amount)
        result = FundOrder(
            family,
            received,
            title,
            Decimal(amount[2]),
            Decimal(nav[1]),
            _money(amount[1]),
            tuple(cells),
        )
    else:
        fund, settlement, units, nav, *money = cells
        _require(
            fund.strip()
            and settlement.strip()
            and "\n" not in fund + settlement
        )
        _require(all(re.fullmatch(_NUMBER, v) for v in (units, nav)))
        _require(all(re.fullmatch(rf"Rs\. {_NUMBER}", v) for v in money))
        amount, load, stt = (Decimal(v[4:]) for v in money)
        result = FundOrder(
            family,
            received,
            fund,
            Decimal(units),
            Decimal(nav),
            amount,
            tuple(cells),
            settlement_type=settlement,
            exit_load=load,
            stt=stt,
        )
    _require(result.units > 0 and result.nav > 0)
    return result


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


class CoinReader:
    """Read Coin and Vested exports.

    The configured prefix includes the investments directory. Zerodha and
    Vested may also have their own folders, which hold no other emails.
    """

    def __init__(self, bucket: str, prefix: str, store=None):
        self.bucket = bucket
        self.prefix = prefix
        self.own_folders = {
            prefix + "zerodha/": "coin-v1",
            prefix + "Vested/": "vested-v1",
        }
        self.store = store or S3DocumentStore()

    def accepts(self, revision: StatementRevision) -> bool:
        return bool(
            self.bucket
            and self.prefix.endswith("/investments/")
            and revision.bucket == self.bucket
            and revision.key.startswith(self.prefix)
        )

    def _own_folder(self, revision):
        return next(filter(revision.key.startswith, self.own_folders), None)

    def check_path(self, revision):
        folder = self._own_folder(revision) or self.prefix
        match = re.fullmatch(
            r"([0-9]{4})/([A-Z][a-z]{2})/([0-9a-f]{64})\.json",
            revision.key[len(folder) :],
        )
        if (
            not self.accepts(revision)
            or not match
            or match[2] not in _MONTHS
            or not revision.version_id.strip()
            or revision.version_id.strip().lower() == "null"
        ):
            raise UnsupportedNotificationPath("Invalid investment path")
        return match

    def read(self, revision: StatementRevision) -> StatementResult:
        path = self.check_path(revision)
        content = self.store.read(
            revision.location, version_id=revision.version_id
        ).content
        try:
            data = json.loads(
                content.decode("utf-8"), object_pairs_hook=_unique
            )
            # Reject malformed text that PostgreSQL cannot store as JSON.
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode(
                "utf-8"
            )
            _require(
                isinstance(data, dict)
                and set(data)
                == {
                    "schema_version",
                    "message_key",
                    "family",
                    "received_at",
                    "processed_at",
                    "headers",
                    "rows",
                }
            )
            family = data["family"]
            vested = data["schema_version"] == "vested-v1"
            _require(data["message_key"] == path[3])
            folder = self._own_folder(revision)
            _require(
                folder is None
                or data["schema_version"] == self.own_folders[folder]
            )
            _require(
                vested
                or data["schema_version"] == "coin-v1"
                and family in _HEADERS
                and data["headers"] in _HEADERS[family]
            )
            received = datetime.fromisoformat(data["received_at"])
            processed = datetime.fromisoformat(data["processed_at"])
            _require(
                received.utcoffset() is not None
                and processed.utcoffset() is not None
                and received.year == int(path[1])
                and _MONTHS[received.month - 1] == path[2]
            )
            rows = data["rows"]
            _require(isinstance(rows, list) and rows)
            if vested:
                movements = read_transactions(
                    family, data["headers"], rows, received
                )
            else:
                orders = tuple(
                    _order(family, received, data["headers"], cells)
                    for cells in rows
                )
        except (
            TypeError,
            ValueError,
            RecursionError,
            ArithmeticError,
        ):  # fmt: skip
            raise StatementValidationError(
                "Malformed investment email"
            ) from None
        if vested:
            return StatementResult(
                reader_key="vested_email_v1",
                institution="Vested",
                source_type="vested_" + family,
                source_uri=revision.location,
                account_identifier=None,
                transactions=[],
                us_transactions=movements,
                metadata={"headers": data["headers"]},
                document_key=document_key(
                    "vested_email_v1", "message", path[3]
                ),
            )
        return StatementResult(
            reader_key="coin_report_v1",
            institution="Coin",
            source_type="coin_" + family,
            source_uri=revision.location,
            account_identifier=None,
            transactions=[],
            orders=orders,
            metadata={
                "headers": data["headers"],
                "reported_check": "NOT_CHECKED",
                "shortened_amounts": sum(
                    data["headers"] == _FUND_AMOUNT and "e+" in row[1]
                    for row in rows
                ),
            },
            document_key=document_key("coin_report_v1", "message", path[3]),
        )
