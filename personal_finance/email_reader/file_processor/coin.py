"""Select an opted-in Coin report without flattening cells or keeping the body."""

import re
from email.utils import getaddresses
from html.parser import HTMLParser

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.core.models import EmailContent

# Gmail labels that hold Coin reports. Their other mail is excluded.
COIN_LABELS = frozenset({"Market/Brokers/Zerodha/Alerts"})
_FUND_AMOUNT = ["Fund", "Amount"]
# Each reviewed sender uses one layout for each report.
_LAYOUTS = {
    ("allotment", "qmailer.zerodha.net"): _FUND_AMOUNT,
    ("redemption", "qmailer.zerodha.net"): _FUND_AMOUNT,
    ("redemption", "mailer.zerodha.com"): [
        "Fund",
        "Settl. type*",
        "Units",
        "Nav",
        "Amount",
        "Exit Load",
        "STT",
    ],
}
_SUBJECT = re.compile(
    r"Coin by Zerodha - (Allotment|Redemption) report - {1,2}"
    r"[0-9]{2}-[0-9]{2}-[0-9]{4}"
)
# Order progress and news. They report no units, so there is nothing to save.
_OTHER_MAIL = re.compile(
    r"Coin by Zerodha (?:- (?:Order report|Order update"
    r"|STP\((?:sell|buy)\) order(?:\(s\))? triggered) -|\u2014 Updates \u2014) .+"
)
_PROCESSED = "Your mutual fund redemption has been processed successfully."
_CREDIT_NOTE = "Amount will be credited directly to your bank account"


def _layout_for(sender: str, subject: str) -> tuple[str, list[str]] | None:
    match = _SUBJECT.fullmatch(subject)
    addresses = getaddresses([sender])
    if not match or len(addresses) != 1:
        return None
    family = match[1].lower()
    local, _, domain = addresses[0][1].rpartition("@")
    labels = _LAYOUTS.get((family, domain.lower()))
    return (family, labels) if local and labels else None


def family_for(sender: str, subject: str) -> str | None:
    """Only the reviewed sender domain and subject pair can export a table."""
    layout = _layout_for(sender, subject)
    return layout[0] if layout else None


def _reject():
    raise EmailReaderError("unrecognized_coin_layout")


class _Tables(HTMLParser):
    """Keep nested layout tables separate and reject ambiguous financial tables."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.tables = []
        self.headings = []
        self.text = []
        self._heading = None

    def handle_starttag(self, tag, attrs):
        if tag == "h1":
            self._heading = []
        if tag == "table":
            if self.stack:
                self.stack[-1]["nested"] = True
            self.stack.append(
                {
                    "rows": [],
                    "cell": None,
                    "row": None,
                    "nested": False,
                    "invalid": False,
                    "wide_rows": [],
                }
            )
        elif self.stack:
            table = self.stack[-1]
            if tag == "tr":
                if table["row"] is not None:
                    table["invalid"] = True
                table["row"] = []
            elif tag in {"td", "th"}:
                if table["row"] is None or table["cell"] is not None:
                    _reject()
                spans = {
                    k: v
                    for k, v in attrs
                    if k in {"colspan", "rowspan"} and v != "1"
                }
                if spans == {"colspan": "2"} and not table["row"]:
                    table["wide_rows"].append(len(table["rows"]))
                elif spans:
                    table["invalid"] = True
                table["cell"] = (tag, [])
            elif table["cell"] is not None:
                if tag == "br":
                    table["cell"][1].append("\n")
                elif tag in {"img", "script", "style", "input", "template"}:
                    table["invalid"] = True

    def handle_data(self, data):
        self.text.append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self.stack:
            table = self.stack[-1]
            if table["cell"] is not None:
                table["cell"][1].append(re.sub(r"\s+", " ", data))
            elif data.strip():
                table["invalid"] = True

    def handle_endtag(self, tag):
        if tag == "h1" and self._heading is not None:
            self.headings.append(" ".join("".join(self._heading).split()))
            self._heading = None
        if tag not in {"td", "th", "tr", "table"}:
            return
        if not self.stack:
            _reject()
        t = self.stack[-1]
        if tag in {"td", "th"}:
            if t["cell"] is None or t["cell"][0] != tag:
                _reject()
            text = "".join(t["cell"][1])
            value = "\n".join(
                " ".join(line.split()) for line in text.split("\n")
            ).strip()
            t["row"].append((tag, value))
            t["cell"] = None
        elif tag == "tr":
            if t["row"] is None or t["cell"] is not None:
                _reject()
            t["rows"].append(t["row"])
            t["row"] = None
        else:
            if t["row"] is not None:
                _reject()
            self.stack.pop()
            if t["nested"] and all(
                tag == "td" and not text
                for row in t["rows"]
                for tag, text in row
            ):
                return
            if any(
                len(row) > 1 or any(tag == "th" for tag, _ in row)
                for row in t["rows"]
            ):
                self.tables.append(t)


def export_table(content: EmailContent) -> dict:
    """Export one complete table, preserving every row including repeated ones."""
    layout = _layout_for(content.sender, content.subject)
    if layout is None:
        if _OTHER_MAIL.fullmatch(content.subject):
            raise NotificationExcludedError("unrelated_investment_email")
        if (
            _SUBJECT.fullmatch(content.subject)
            or "coin by zerodha" in content.subject.lower()
        ):
            _reject()
        raise NotificationExcludedError("unrelated_investment_email")
    family, labels = layout
    tables, headings, text = [], [], []
    for part in content.parts:
        if part.mime_type == "text/html":
            parser = _Tables()
            try:
                parser.feed(part.content)
                parser.close()
            except ValueError, AssertionError, RecursionError:
                _reject()
            if parser.stack:
                _reject()
            tables.extend(parser.tables)
            headings.extend(parser.headings)
            text.append(" ".join("".join(parser.text).split()))
    if len(tables) != 1:
        _reject()
    # Failed orders use the same table, so the email must report a success.
    if labels == _FUND_AMOUNT:
        if headings != [family.capitalize() + " success"]:
            _reject()
    elif headings or not any(_PROCESSED in part for part in text):
        _reject()
    table = tables[0]
    header, *body = table["rows"]
    if table["wide_rows"]:
        # The current redemption report ends with a note about the credit.
        if (
            family != "redemption"
            or labels != _FUND_AMOUNT
            or table["wide_rows"] != [len(body)]
            or len(body[-1]) != 1
            or not body[-1][0][1].startswith(_CREDIT_NOTE)
        ):
            _reject()
        body.pop()
    if (
        table["invalid"]
        or table["nested"]
        or not body
        or header != [("th", v) for v in labels]
        or any(
            len(row) != len(labels) or any(tag != "td" for tag, _ in row)
            for row in body
        )
    ):
        _reject()
    return {
        "schema_version": "coin-v1",
        "family": family,
        "headers": labels,
        "rows": [[v for _, v in row] for row in body],
    }
