"""A validated email alert and the reasons for rejecting one."""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal


class UnsupportedNotificationPath(ValueError):
    """The object is neither a PDF nor an approved notification file."""


class UnsupportedNotificationSchema(ValueError):
    """The document does not follow the version 3 notification contract."""


class InvalidNotificationPayload(ValueError):
    """A version 3 document has a missing, malformed or inconsistent value."""


@dataclass(frozen=True, slots=True)
class TransactionNotification:
    """One provisional alert. It is not a confirmed statement posting."""

    message_key: str
    schema_version: int
    provider: str
    message_id: str
    thread_id: str
    selected_label: str
    received_at: datetime
    processed_at: datetime

    # The 16 body fields, under their JSON names.
    transaction_date: date
    posted_date: date | None
    description: str
    direction: str
    amount: Decimal
    currency: str
    reward_points: int | None
    source_comments: str | None
    institution_code: str
    statement_type: str
    account_reference: str | None
    reference_number: str | None
    running_balance: Decimal | None
    value_date: date | None
    transaction_time: time | None
    source_page_number: None
