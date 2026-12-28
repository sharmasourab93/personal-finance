"""Provide one synthetic alert per supported label.

The wording follows the layouts described in
docs/proposals/email-notifications.md. No text, identifier, or amount comes from a real message.
"""

from typing import NamedTuple


class Sample(NamedTuple):
    """One alert with the transaction fields that differ from null."""

    sender: str
    subject: str
    mime_type: str
    content: str
    fields: dict


FIELDS = (
    "transaction_date",
    "posted_date",
    "description",
    "direction",
    "amount",
    "currency",
    "reward_points",
    "source_comments",
    "institution_code",
    "statement_type",
    "account_reference",
    "reference_number",
    "running_balance",
    "value_date",
    "transaction_time",
    "source_page_number",
)


def expected_body(sample):
    """Fill every omitted contract field with null."""
    return dict.fromkeys(FIELDS) | sample.fields


def _hdfc(merchant):
    return (
        "<html><head><style>p {color: red}</style></head><body>"
        "<img src='cid:logo'><p>Dear Customer,</p>"
        "<p>Rs.1,250.50 is debited from your HDFC Bank Credit Card ending "
        f"<b>0000</b> towards {merchant} on 31 Dec, 2026 at 09:15:30.</p>"
        "<p>Never share your OTP. If this transaction failed, call us.</p>"
        "</body></html>"
    )


_HDFC_FIELDS = {
    "transaction_date": "2026-12-31",
    "direction": "debit",
    "amount": "1250.50",
    "currency": "INR",
    "institution_code": "hdfc_credit_card",
    "statement_type": "credit_card",
    "account_reference": "0000",
    "transaction_time": "09:15:30",
}

SAMPLES = {
    "Bank/HDFC/CCExpense": Sample(
        "HDFC Bank <alerts@hdfcbank.net>",
        "Credit Card transaction alert",
        "text/html",
        _hdfc("SAMPLESTORE"),
        _HDFC_FIELDS | {"description": "SAMPLESTORE"},
    ),
    "Bank/HDFC/Update": Sample(
        "alerts@hdfcbank.net",
        "Update on your Credit Card",
        "text/html",
        _hdfc("BOOKS ON WHEELS &amp; CO"),
        _HDFC_FIELDS | {"description": "BOOKS ON WHEELS & CO"},
    ),
    "Bank/SBI/Transactions": Sample(
        "alerts@alerts.sbi.co.in",
        "NEFT credit",
        "text/html",
        "<p>Your account has been credited through NEFT.</p><table>"
        "<tr><td>Account No</td><td>XXXXXXX0000</td></tr>"
        "<tr><td>Amount</td><td>INR 1,05,000.00</td></tr>"
        "<tr><td>UTR No</td><td>TEST00000000001</td></tr>"
        "<tr><td>Date</td><td>31/12/2026</td></tr>"
        "<tr><td>Sender</td><td>EXAMPLE EMPLOYER LTD</td></tr></table>",
        {
            "transaction_date": "2026-12-31",
            "description": "EXAMPLE EMPLOYER LTD",
            "direction": "credit",
            "amount": "105000.00",
            "currency": "INR",
            "source_comments": "NEFT",
            "institution_code": "sbi_bank_account",
            "statement_type": "bank_account",
            "account_reference": "XXXXXXX0000",
            "reference_number": "TEST00000000001",
        },
    ),
    "Bank/SBI/SBICC/Expenses": Sample(
        "alerts@sbicard.com",
        "Transaction alert",
        "text/html",
        "<div>Rs.499.00 spent on your SBI Credit Card ending 0000 at "
        "EXAMPLE CAFE on 31/12/26.</div>"
        "<div>Get Rs.500 cashback on your next purchase.</div>",
        {
            "transaction_date": "2026-12-31",
            "description": "EXAMPLE CAFE",
            "direction": "debit",
            "amount": "499.00",
            "currency": "INR",
            "institution_code": "sbi_credit_card",
            "statement_type": "credit_card",
            "account_reference": "0000",
        },
    ),
    "Bank/SBI": Sample(
        "alerts@alerts.sbi.co.in",
        "Transaction alert",
        "text/plain",
        "Dear Customer,\r\nYour A/c XX0000 is debited by Rs.2,000 on "
        "31.12.26 towards SI fund\r\ntransfer to EXAMPLE SAVINGS "
        "Ref No 000012345678.\r\nRegards,\r\nSBI",
        {
            "transaction_date": "2026-12-31",
            "description": "EXAMPLE SAVINGS",
            "direction": "debit",
            "amount": "2000",
            "currency": "INR",
            "source_comments": "Standing instruction",
            "institution_code": "sbi_bank_account",
            "statement_type": "bank_account",
            "account_reference": "XX0000",
            "reference_number": "000012345678",
        },
    ),
    "Bank/ICICI": Sample(
        "alerts@icicibank.com",
        "Interest credit alert",
        "text/html",
        "Your ICICI Bank Account XX000 has been credited with INR 123 on "
        "31-Dec-26. Info: Interest credit for the period 01-10-2026 to "
        "31-12-2026. The Available Balance is INR 9,999.99.",
        {
            "transaction_date": "2026-12-31",
            "description": "Interest credit",
            "direction": "credit",
            "amount": "123",
            "currency": "INR",
            "source_comments": "Interest period 01-10-2026 to 31-12-2026",
            "institution_code": "icici_bank_account",
            "statement_type": "bank_account",
            "account_reference": "XX000",
        },
    ),
    "Bank/ICICI/ICICI-CC": Sample(
        "alerts@icicibank.com",
        "Transaction alert for your Credit Card",
        "text/html",
        "<td>Your ICICI Bank Credit Card XX0000 has been used for a "
        "transaction of INR 1,250.00 on Dec 31, 2026 at 09:15:30. Info: "
        "UPI-000123456789-DR. EXAMPLE STORES. The Available Credit Limit "
        "on your card is INR 80,000.00 and Total Credit Limit is INR "
        "1,00,000.00.</td>",
        {
            "transaction_date": "2026-12-31",
            "description": "DR. EXAMPLE STORES",
            "direction": "debit",
            "amount": "1250.00",
            "currency": "INR",
            "source_comments": "UPI",
            "institution_code": "icici_credit_card",
            "statement_type": "credit_card",
            "account_reference": "XX0000",
            "reference_number": "000123456789",
        },
    ),
    "Bank/Scapia": Sample(
        "alerts@scapia.cards",
        "Payment successful",
        "text/html",
        "<p>Your payment on card ending 0000 was successful on 31-12-2026 "
        "at 09:15 PM.</p><table><tr><td>Amount</td><td>&#8377;750.25</td>"
        "</tr><tr><td>Merchant</td><td>EXAMPLE TRAVEL</td></tr></table>",
        {
            "transaction_date": "2026-12-31",
            "description": "EXAMPLE TRAVEL",
            "direction": "debit",
            "amount": "750.25",
            "currency": "INR",
            "institution_code": "federal_credit_card",
            "statement_type": "credit_card",
            "account_reference": "0000",
            "transaction_time": "21:15",
        },
    ),
}
