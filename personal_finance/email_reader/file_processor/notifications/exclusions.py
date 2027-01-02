"""Tell a completed payment from a message that reports none."""

from __future__ import annotations

import re

from email_reader.file_processor.notifications.patterns import (
    MONEY,
    pattern,
)

COMPLETED = pattern(
    MONEY + r" (?:is|was|has been|have been) (?:successfully )?"
    r"(?:debited|credited|spent|refunded|reversed|withdrawn|paid|charged)\b"
)
MOVEMENT = pattern(
    r"\b(?:debited|credited|spent|withdrawn|refunded|reversed|received"
    r"|used for a transaction|thank you for using your HDFC Bank (?:credit "
    r")?card"
    r"|has credit for|debit by|successfully paid using|you have made a(?:n "
    r"online)? payment)\b"
)
UNSUCCESSFUL = pattern(
    r"\b(?:transaction|txn|payment|purchase|transfer|attempt)\b.{0,120}?"
    r"\b(?:declined|unsuccessful|rejected|failed|not successful"
    r"|could not be (?:processed|completed))\b"
)
REVERSED = pattern(r"\b(?:is|was|has been|have been) (?:refunded|reversed)\b")
_CONDITIONAL = re.compile(r"\b(?:if|in case|when|should|unless)\b", re.I)
_SENTENCE_END = re.compile(r"(?<!\bRs)[.!?]\s+", re.I)


# Each body pattern must identify the notice itself, not a security footer.
_BODY_EXCLUSIONS = (
    (
        "one_time_password",
        pattern(
            r"\b\d{4,8} is (?:your|the) (?:\w+ ){0,3}(?:OTP|one[- ]time password)"
            r"|\b(?:OTP|one[- ]time password)\b[^.\n]{0,80}? is:? \d{4,8}\b"
        ),
    ),
    (
        "kyc_notice",
        pattern(
            r"\b(?:update|complete|submit|verify|renew) (?:your )?(?:re-?)?KYC\b"
            r"|\bKYC\b[^.\n]{0,60}\b(?:due|pending|expir\w+|updat\w+)\b"
        ),
    ),
    (
        "payment_reminder",
        pattern(
            r"\b(?:minimum|total) amount due\b|\bpayment due date\b"
            r"|\bpayment (?:is|was) (?:over)?due\b"
        ),
    ),
    (
        "marketing",
        pattern(
            r"\bpre-?approved\b|\bexclusive offers?\b|\boffer (?:is )?valid\b"
            r"|\blimited[- ]period offer\b"
        ),
    ),
)
SUBJECT_EXCLUSIONS = (
    (
        "one_time_password",
        pattern(r"\bOTP\b|\bone[- ]time password\b"),
    ),
    ("kyc_notice", pattern(r"\b(?:re-?)?KYC\b")),
    (
        "unsuccessful_attempt",
        pattern(r"\b(?:declined|unsuccessful|failed)\b"),
    ),
    (
        "payment_reminder",
        pattern(r"\bpayment (?:over)?due\b|\bpayment reminder\b"),
    ),
    ("account_login", pattern(r"\blogin alert\b")),
    ("account_statement", pattern(r"\bcredit card statement for\b")),
    ("marketing", _BODY_EXCLUSIONS[3][1]),
)


def reports(text: str, pattern: re.Pattern[str]) -> bool:
    """Find a stated outcome and ignore conditional advice in footers."""
    return any(
        pattern.search(sentence) and not _CONDITIONAL.search(sentence)
        for sentence in _SENTENCE_END.split(" ".join(text.split()))
    )


def exclusion_reason(text: str) -> str | None:
    """Name a positively identified non-transaction message."""
    if COMPLETED.search(text):
        return None
    if reports(text, UNSUCCESSFUL):
        return "unsuccessful_attempt"
    # A possible movement in an unknown layout must stay visible for review.
    if MOVEMENT.search(text):
        return None
    return next(
        (code for code, rule in _BODY_EXCLUSIONS if rule.search(text)), None
    )
