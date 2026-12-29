"""Export one Vested account email as printed cells, without its body."""

import re
from datetime import date, datetime
from email.utils import getaddresses

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.core.models import EmailContent
from email_reader.file_processor.mail_text_processor import html_text

# Gmail labels that hold Vested mail. Their other mail is excluded.
VESTED_LABELS = frozenset({"Market/Brokers/Vested"})
# Only this sender reports account events. Marketing, bank approvals and login
# codes come from other addresses.
_SENDER_DOMAIN = "alerts.vestedfinance.com"
# Older emails leave out orders and round the units, so the earlier rows are
# typed by hand. Reading both would count them twice.
FIRST_DAY = date(2025, 4, 1)

_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_MONEY = r"\$[0-9][0-9,]*(?:\.[0-9]+)?"
_FUND = r"(?P<{}>\S.{{0,120}}?) ?\((?P<{}>[A-Z][A-Z0-9.]{{0,9}})\)"
# A recurring order prints a comma after the time.
_CLOCK = r"[0-9]{2}:[0-9]{2} [ap]m,? [0-9]{1,2}/[0-9]{1,2}/[0-9]{4} IST"
_GREETING = r"^(?:Vested Finance )?Hi [^,]{1,100}, "
_CLOSING = r" Happy investing!"

# The whole message must match, from the greeting to the closing line.
_ORDER = re.compile(
    _GREETING
    + r"Your (?P<family>buy|sell) order (?:for (?P<named>\S.*?) )?"
    + rf"for (?P<total>{_MONEY}) has been successfully completed\. "
    + r"You can view the details of this transaction below: "
    + r"Name of Stock/ETF: "
    + _FUND.format("name", "symbol")
    + rf" Quantity: (?P<units>{_NUMBER}) "
    + rf"Amount: (?P<amount>{_MONEY}) \((?P<price>{_MONEY})/per share\) "
    + rf"Transaction Date: (?P<when>{_CLOCK})"
    + r"(?: You can review your portfolio for the latest changes\.)?"
    + _CLOSING
)
_DIVIDEND = re.compile(
    _GREETING
    + rf"You have received a (?P<total>{_MONEY}) dividend payout "
    + rf"\((?P<price>{_MONEY})/share\) for your investment in "
    + _FUND.format("named", "code")
    + r"\. Dividend Details: Stock/ETF Name: "
    + _FUND.format("name", "symbol")
    + rf" Dividend Amount: (?P<amount>{_MONEY}) "
    + r"Payout Date: (?P<when>[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}) "
    + r"Note ?- ?The dividend amount shown above is before tax\. "
    + r"The final amount credited may be lower due to the applicable "
    + r"dividend withholding tax\."
    + _CLOSING
)
_DEPOSIT = re.compile(
    _GREETING
    + rf"(?P<amount>{_MONEY}) has been successfully deposited into your "
    + r"Vested account\. You can now invest in your favorite US stocks "
    + r"and ETFs\."
    + _CLOSING
)
# Each purchase is one row. "and 1 others" means that the table is not
# complete, so that wording does not match.
_RECURRING_ROW = (
    rf"(\S.{{0,120}}?) ({_NUMBER}) ({_MONEY}) \(({_MONEY})/share\) "
)
_RECURRING = re.compile(
    _GREETING
    + r"Your following recurring investments were successfully completed at "
    + rf"(?P<when>{_CLOCK}) Instrument Name Quantity Amount \(\$\) "
    + rf"(?P<rows>(?:{_RECURRING_ROW})+)"
    + r"You can review your updated portfolio for the latest changes\."
    + _CLOSING
)

HEADERS = {
    "order": ["Name", "Symbol", "Quantity", "Amount", "Price", "Date"],
    "recurring": ["Name", "Quantity", "Amount", "Price", "Date"],
    "dividend": ["Name", "Symbol", "Amount", "Per Share", "Date"],
    "deposit": ["Amount"],
}
# Settings of a recurring order. No money moves.
_NO_MOVEMENT = re.compile(
    r"Recurring investment activated for \S.*"
    r"|\S.* recurring investment stopped\b.*"
)
_REPORTS_MOVEMENT = re.compile(
    r"Your (?:\S.* (?:(?:buy|sell) order is complete"
    r"|dividend payout is here|deposit in US Stocks)|SIPs are )"
)


def _text(content: EmailContent) -> str:
    """Join the visible text of the HTML part on one line."""
    parts = [p.content for p in content.parts if p.mime_type == "text/html"]
    if len(parts) != 1:
        raise EmailReaderError("unrecognized_vested_layout")
    return " ".join(html_text(parts[0]).split())


def _read(text: str) -> tuple[str, list[list[str]]] | None:
    """Return the family and printed rows of a known layout."""
    if match := _ORDER.match(text):
        # A sale does not repeat the fund name in its first sentence.
        if (
            match["total"] != match["amount"]
            or match["named"] not in (None, match["name"])
            or (match["family"] == "buy") != bool(match["named"])
        ):
            return None
        names = ("name", "symbol", "units", "amount", "price", "when")
        return match["family"], [[match[name] for name in names]]
    if match := _DIVIDEND.match(text):
        if (match["total"], match["named"], match["code"]) != (
            match["amount"],
            match["name"],
            match["symbol"],
        ):
            return None
        names = ("name", "symbol", "amount", "price", "when")
        return "dividend", [[match[name] for name in names]]
    if match := _DEPOSIT.match(text):
        return "deposit", [[match["amount"]]]
    if match := _RECURRING.match(text):
        rows = re.findall(_RECURRING_ROW, match["rows"])
        return "recurring", [[*row, match["when"]] for row in rows]
    return None


def export_event(content: EmailContent, received: datetime) -> dict:
    """Export a purchase, sale, dividend or deposit. Refuse unknown layouts."""
    addresses = getaddresses([content.sender])
    domain = (
        addresses[0][1].rpartition("@")[2].lower()
        if len(addresses) == 1
        else ""
    )
    if domain != _SENDER_DOMAIN:
        raise NotificationExcludedError("unrelated_investment_email")
    if received.date() < FIRST_DAY:
        raise NotificationExcludedError("before_first_vested_day")
    subject = content.subject.strip()
    if _NO_MOVEMENT.fullmatch(subject):
        raise NotificationExcludedError("unrelated_investment_email")

    text = _text(content)
    found = _read(text)
    if found is None:
        # A notice can carry the subject of an order. It prints no money and
        # leaves the fund out of its subject.
        body = text.partition("Disclaimer")[0]
        if _REPORTS_MOVEMENT.match(subject) or re.search(r"\$ ?[0-9]", body):
            raise EmailReaderError("unrecognized_vested_layout")
        raise NotificationExcludedError("unrelated_investment_email")
    family, rows = found
    return {
        "schema_version": "vested-v1",
        "family": family,
        "headers": HEADERS["order" if family in ("buy", "sell") else family],
        "rows": rows,
    }
