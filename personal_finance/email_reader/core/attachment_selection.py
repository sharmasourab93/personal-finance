"""Choose which PDFs BookKeeper reads under each investment label."""

import re
from dataclasses import dataclass
from email.utils import getaddresses
from re import Pattern
from typing import Literal

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import ExtractionRegistration


@dataclass(frozen=True)
class AttachmentRule:
    sender_domain: str
    subject: Pattern[str]
    filename: Pattern[str]
    action: Literal["PROCESS", "ARCHIVE", "EXCLUDE"]


# Only the funds attachment is in scope. The sibling securities report
# and other messages stay outside BookKeeper until separately supported.
_WEEKLY = re.compile(
    r"Weekly Account Statement for [A-Za-z0-9]+ [0-9]{4}-[0-9]{2}-[0-9]{2} - [0-9]{4}-[0-9]{2}-[0-9]{2}"
)
WEEKLY_FUNDS = AttachmentRule(
    sender_domain="reportsmailer.zerodha.net",
    subject=_WEEKLY,
    filename=re.compile(r"[A-Za-z0-9]+-funds\.pdf", re.IGNORECASE),
    action="PROCESS",
)
# Until June 2026 the same ledger had another subject and filename.
WEEKLY_FUNDS_OLDER = AttachmentRule(
    sender_domain="reportsmailer.zerodha.net",
    subject=re.compile(
        r"Weekly Equity Statements for [A-Za-z0-9]+; period: "
        r"[0-9]{4}/[0-9]{2}/[0-9]{2} - [0-9]{4}/[0-9]{2}/[0-9]{2}"
    ),
    filename=re.compile(
        r"weekly-account-statement_[A-Za-z0-9]+\.pdf", re.IGNORECASE
    ),
    action="PROCESS",
)
# The other mail under the same label, such as margin and holding statements,
# matches no rule and is archived.
CONTRACT_NOTE = AttachmentRule(
    sender_domain="reportsmailer.zerodha.net",
    subject=re.compile(
        r"Combined Equity Contract Note for [A-Za-z0-9]+ - "
        r"[A-Z][a-z]+ [0-9]{1,2}, [0-9]{4}"
    ),
    filename=re.compile(
        r"[0-9]{2}-[0-9]{2}-[0-9]{4}-contract-notes_[A-Za-z0-9]+\.pdf",
        re.IGNORECASE,
    ),
    action="PROCESS",
)
CDSL_CAS = AttachmentRule(
    sender_domain="cdslstatement.com",
    subject=re.compile(
        r"CDSL Consolidated Account Statement \(CAS\) across Mutual Funds "
        r"and Depositories for-[A-Z]{3}[0-9]{4}(?:-[0-9]+)+"
    ),
    filename=re.compile(r"[A-Z]{3}[0-9]{4}_[A-Z0-9]+_TXN\.pdf", re.IGNORECASE),
    action="PROCESS",
)
# The contribution alerts under the same label have no PDF. The statements for
# March and for its financial year have the same filename.
NPS_STATEMENT = AttachmentRule(
    sender_domain="mailer.proteantech.in",
    subject=re.compile(
        r"(?:Monthly|Annual) Transaction Statement of your NPS account for "
        r"the period [0-9]{2}-[A-Z][a-z]{2}-[0-9]{4} TO "
        r"[0-9]{2}-[A-Z][a-z]{2}-[0-9]{4}"
    ),
    filename=re.compile(r"[0-9]+_[A-Z][a-z]{2}[0-9]{4}\.pdf", re.IGNORECASE),
    action="PROCESS",
)

# BookKeeper uses the same name in notifications.py.
ARCHIVE_FOLDER = "unsupported"

# The rules for each Gmail label. A PDF that matches none is archived. Labels
# that are not listed, such as bank statements, send every PDF to BookKeeper.
PDF_RULES: dict[str, tuple[AttachmentRule, ...]] = {
    "Market/Brokers/Zerodha/Statements": (
        WEEKLY_FUNDS,
        WEEKLY_FUNDS_OLDER,
        CONTRACT_NOTE,
    ),
    "Market/Brokers/CDSL": (CDSL_CAS,),
    "IT/Retirals/NPS": (NPS_STATEMENT,),
}


def select(
    registration: ExtractionRegistration, filename: str
) -> tuple[str, str]:
    rules = PDF_RULES[registration.password_alias]
    addresses = getaddresses([registration.sender or ""])
    if len(addresses) != 1 or not addresses[0][1]:
        return "ARCHIVE", "unknown_pdf"
    local, _, domain = addresses[0][1].rpartition("@")
    if not local:
        return "ARCHIVE", "unknown_pdf"
    domain = domain.lower()
    matches = [
        r.action
        for r in rules
        if domain == r.sender_domain
        and r.subject.fullmatch(registration.subject or "")
        and r.filename.fullmatch(filename)
    ]
    if len(matches) != 1:
        return "ARCHIVE", "ambiguous_pdf" if matches else "unknown_pdf"
    if matches[0] not in ("PROCESS", "ARCHIVE", "EXCLUDE"):
        raise EmailReaderError("invalid_statement_configuration")
    return matches[0], "rule_matched"


def destination_prefix(prefix: str | None, action: str) -> str:
    """Return the folder for one PDF, inside the label's investments path.

    Archived files share the path, so one S3 permission covers both. BookKeeper
    acknowledges the archive folder without opening its files.
    """
    parent = (prefix or "").rstrip("/")
    parts = parent.split("/")
    if (
        len(parts) < 3
        or parts[1:3] != ["statements", "investments"]
        or ARCHIVE_FOLDER in parts
    ):
        raise EmailReaderError("invalid_statement_s3_prefix")
    return f"{parent}/{ARCHIVE_FOLDER}" if action == "ARCHIVE" else parent
