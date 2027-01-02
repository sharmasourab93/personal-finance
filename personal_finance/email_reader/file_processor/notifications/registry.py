"""Choose the template of a Gmail label, and read one alert with it."""

from __future__ import annotations

from email.utils import getaddresses
from typing import Any

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.file_processor.coin import COIN_LABELS
from email_reader.file_processor.notifications.exclusions import (
    MOVEMENT,
    SUBJECT_EXCLUSIONS,
)
from email_reader.file_processor.notifications.hdfc import (
    HdfcCCExpense,
    HdfcUpdate,
)
from email_reader.file_processor.notifications.icici import (
    IciciCCNotification,
    IciciNotification,
)
from email_reader.file_processor.notifications.processor import (
    NotificationProcessor,
)
from email_reader.file_processor.notifications.sbi_bank import (
    SbiNotification,
    SbiTransactions,
)
from email_reader.file_processor.notifications.sbi_card import SbiCCExpenses
from email_reader.file_processor.notifications.scapia import ScapiaNotification
from email_reader.file_processor.vested import VESTED_LABELS

_PROCESSORS: dict[str, type[NotificationProcessor]] = {
    "Bank/HDFC/CCExpense": HdfcCCExpense,
    "Bank/HDFC/Update": HdfcUpdate,
    "Bank/SBI/Transactions": SbiTransactions,
    "Bank/SBI/SBICC/Expenses": SbiCCExpenses,
    "Bank/SBI": SbiNotification,
    "Bank/ICICI": IciciNotification,
    "Bank/ICICI/ICICI-CC": IciciCCNotification,
    "Bank/Scapia": ScapiaNotification,
}


def _processor(label: str) -> type[NotificationProcessor]:
    """Choose a class by the exact label."""
    try:
        return _PROCESSORS[label]
    except KeyError:
        raise EmailReaderError("unsupported_notification_label") from None


_COIN_TEMPLATE = object()
_VESTED_TEMPLATE = object()


def notification_template(label: object) -> object | None:
    """Identify a label's template so discovery can compare overlaps."""
    if isinstance(label, str) and label in COIN_LABELS:
        return _COIN_TEMPLATE
    if isinstance(label, str) and label in VESTED_LABELS:
        return _VESTED_TEMPLATE
    processor = _PROCESSORS.get(label) if isinstance(label, str) else None
    return processor.patterns if processor is not None else None


def check_notification_source(
    label: str, *, sender: str, subject: str, body: str
) -> None:
    """Check the issuer and subject before the body is parsed."""
    processor = _processor(label)
    addresses = [address for _, address in getaddresses([sender]) if address]
    domain = (
        addresses[0].rpartition("@")[2].lower() if len(addresses) == 1 else ""
    )
    if not any(
        domain == allowed or domain.endswith("." + allowed)
        for allowed in processor.sender_domains
    ):
        raise EmailReaderError("unsupported_notification_issuer")
    # A completed movement in the body overrides a subject-only exclusion.
    if not MOVEMENT.search(body):
        for reason, rule in SUBJECT_EXCLUSIONS:
            if rule.search(subject):
                raise NotificationExcludedError(reason)
    if not processor.subject.search(subject):
        raise EmailReaderError("unsupported_notification_subject")


def extract_notification(label: str, body: str) -> dict[str, Any]:
    """Return the validated transaction fields for one normalized alert."""
    return _processor(label)().extract(body)
