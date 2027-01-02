"""Extract one validated transaction from a bank or card alert.

Each bank has its own file of templates. An unknown layout raises instead of
guessing. Regression tests use synthetic alerts.
"""

from email_reader.file_processor.notifications.registry import (
    check_notification_source,
    extract_notification,
    notification_template,
)

__all__ = [
    "check_notification_source",
    "extract_notification",
    "notification_template",
]
