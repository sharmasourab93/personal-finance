"""Test alert templates with synthetic messages."""

import pytest

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.core.models import EmailBodyPart, EmailContent
from email_reader.file_processor import MailTextProcessor, extract_notification
from email_reader.file_processor.notification_processor import (
    check_notification_source,
    notification_template,
)
from notification_samples import SAMPLES, expected_body

_HDFC = "Bank/HDFC/CCExpense"
_SBI_NEFT = "Bank/SBI/Transactions"
_SBI_CARD = "Bank/SBI/SBICC/Expenses"
_SBI = "Bank/SBI"
_ICICI = "Bank/ICICI"
_ICICI_CARD = "Bank/ICICI/ICICI-CC"
_SCAPIA = "Bank/Scapia"


def text(label):
    sample = SAMPLES[label]
    part = EmailBodyPart(sample.mime_type, sample.content)
    return MailTextProcessor.notification_text(
        EmailContent("", "", "", "", (part,))
    )


def changed(label, old, new):
    body = text(label)
    assert old in body
    return body.replace(old, new)


def failure(label, body):
    with pytest.raises(EmailReaderError) as raised:
        extract_notification(label, body)
    assert not isinstance(raised.value, NotificationExcludedError)
    return raised.value.code


@pytest.mark.parametrize("label", SAMPLES)
def test_extracts_all_contract_fields(label):
    result = extract_notification(label=label, body=text(label))

    assert result == expected_body(SAMPLES[label])
    assert len(result) == 16


@pytest.mark.parametrize("label", SAMPLES)
def test_two_events_are_never_reduced_to_one(label):
    body = text(label)

    assert failure(label, f"{body}\n{body}") == "ambiguous_notification_event"


@pytest.mark.parametrize("label", SAMPLES)
def test_unknown_layout_is_a_visible_failure(label):
    body = "INR 10 moved in a layout this reader does not know."

    assert failure(label, body) == "unrecognized_notification_layout"


def test_malformed_second_event_does_not_lend_its_values():
    body = text(_HDFC)
    first = body.replace("on 31 Dec, 2026 at 09:15:30", "")

    assert failure(_HDFC, f"{first}\n{body}") == "ambiguous_notification_event"


@pytest.mark.parametrize(
    "addition",
    [
        "Rs.75.00 was refunded to your card.",
        "This transaction was reversed.",
        "Your payment was declined.",
    ],
)
def test_competing_outcomes_are_ambiguous(addition):
    body = f"{text(_HDFC)}\n{addition}"

    assert failure(_HDFC, body) == "ambiguous_notification_event"


@pytest.mark.parametrize(
    ("label", "old", "new", "code"),
    [
        (_HDFC, "1,250.50", "12,50.50", "invalid_notification_amount"),
        (_HDFC, "1,250.50", "1,250.505", "invalid_notification_amount"),
        (_HDFC, "1,250.50", "-1,250.50", "unrecognized_notification_layout"),
        (_HDFC, "31 Dec", "32 Dec", "invalid_notification_date"),
        (_HDFC, "09:15:30", "25:15:30", "invalid_notification_time"),
        (_SBI_CARD, "31/12/26", "31/13/26", "invalid_notification_date"),
        (_SCAPIA, "09:15 PM", "21:15 PM", "invalid_notification_time"),
        (
            _SCAPIA,
            "EXAMPLE TRAVEL",
            "",
            "unrecognized_notification_layout",
        ),
        (
            _SBI_NEFT,
            "EXAMPLE EMPLOYER LTD",
            "",
            "unrecognized_notification_layout",
        ),
        (
            _ICICI,
            "Interest credit for the period",
            "Salary for the period",
            "unrecognized_notification_layout",
        ),
    ],
)
def test_invalid_required_values_fail_closed(label, old, new, code):
    assert failure(label, changed(label, old, new)) == code


@pytest.mark.parametrize(
    ("label", "old", "new", "field"),
    [
        (_SBI_NEFT, "UTR No\tTEST00000000001", "", "reference_number"),
        (_SBI_NEFT, "XXXXXXX0000", "12345678901", "account_reference"),
        (_SCAPIA, " at 09:15 PM", "", "transaction_time"),
        (_SCAPIA, "09:15 PM", "09:15", "transaction_time"),
        (
            _ICICI,
            " for the period 01-10-2026 to 31-12-2026",
            "",
            "source_comments",
        ),
        (_ICICI_CARD, "UPI-000123456789-", "", "reference_number"),
    ],
)
def test_missing_or_unsafe_optional_values_are_null(label, old, new, field):
    result = extract_notification(label, changed(label, old, new))

    assert result[field] is None
    assert len(result) == 16


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("09:15:30", None),
        ("12:15:30", None),
        ("21:15:30", "21:15:30"),
        ("00:15:30", "00:15:30"),
        ("09:15 PM", "21:15"),
        ("12:15 AM", "00:15"),
    ],
)
def test_unmarked_twelve_hour_time_is_null(printed, expected):
    body = changed(_ICICI_CARD, "09:15:30", printed)

    assert (
        extract_notification(_ICICI_CARD, body)["transaction_time"] == expected
    )


@pytest.mark.parametrize(
    ("printed", "amount", "currency"),
    [
        ("INR 1,00,000", "100000", "INR"),
        ("Rs 100,000.10", "100000.10", "INR"),
        ("\u20b90.05", "0.05", "INR"),
        ("USD 12.50", "12.50", "USD"),
    ],
)
def test_amounts_keep_their_exact_digits(printed, amount, currency):
    body = changed(_HDFC, "Rs.1,250.50", printed)
    result = extract_notification(_HDFC, body)

    assert (result["amount"], result["currency"]) == (amount, currency)


@pytest.mark.parametrize(
    ("ending", "mode", "reference"),
    [
        ("on 31-12-26 via UPI (Ref No. 000012345678)", "UPI", "000012345678"),
        ("via UPI on 31-12-26 (Ref No. 000012345678)", "UPI", "000012345678"),
        ("via UPI on 31/12/26", "UPI", None),
        ("on 31-12-26", None, None),
    ],
)
def test_sbi_card_upi_wording(ending, mode, reference):
    body = changed(_SBI_CARD, "on 31/12/26", ending)
    result = extract_notification(_SBI_CARD, body)

    assert result["description"] == "EXAMPLE CAFE"
    assert result["transaction_date"] == "2026-12-31"
    assert result["source_comments"] == mode
    assert result["reference_number"] == reference


def test_icici_interest_paid_narration_drops_the_repeated_account():
    body = changed(
        _ICICI,
        "Interest credit for the period 01-10-2026",
        "XX000:Int.Pd:01-10-2026",
    )
    result = extract_notification(_ICICI, body)

    assert result["description"] == "Int.Pd"
    assert (
        result["source_comments"] == "Interest period 01-10-2026 to 31-12-2026"
    )


def test_heading_row_table_and_its_extra_row():
    heading = "Account No\tAmount (INR)\tUTR\tDate\tSender"
    row = "XX0000\t5,000.00\tTEST0000001\t31/12/2026\tEXAMPLE SENDER"
    body = f"NEFT credit received\n{heading}\n{row}"

    result = extract_notification(_SBI_NEFT, body)

    assert result["amount"] == "5000.00"
    assert result["description"] == "EXAMPLE SENDER"
    assert result["reference_number"] == "TEST0000001"
    assert (
        failure(_SBI_NEFT, f"{body}\n{row}") == "ambiguous_notification_event"
    )
    assert (
        failure(_SBI_NEFT, f"NEFT credit\n{heading}")
        == "unrecognized_notification_layout"
    )


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("123456 is your OTP for a payment of INR 50.", "one_time_password"),
        ("Your one-time password is 123456.", "one_time_password"),
        ("Please update your KYC at a branch.", "kyc_notice"),
        ("Your payment due date is 31/12/2026.", "payment_reminder"),
        ("You have a pre-approved loan.", "marketing"),
        (
            "Your transaction of Rs. 500 was declined.",
            "unsuccessful_attempt",
        ),
    ],
)
@pytest.mark.parametrize("label", [_HDFC, _SBI, _SCAPIA])
def test_recognized_non_transactions_are_excluded(label, body, reason):
    with pytest.raises(NotificationExcludedError) as raised:
        extract_notification(label, body)

    assert raised.value.code == reason


def test_unsuccessful_scapia_payment_is_excluded():
    body = changed(_SCAPIA, "was successful", "was unsuccessful")

    with pytest.raises(NotificationExcludedError) as raised:
        extract_notification(_SCAPIA, body)

    assert raised.value.code == "unsuccessful_attempt"


@pytest.mark.parametrize(
    "footer", ["Please update your KYC.", "An earlier payment was declined."]
)
def test_unknown_movement_is_never_excluded_by_other_text(footer):
    body = f"INR 50 was debited by a new method. {footer}"

    assert failure(_HDFC, body) == "unrecognized_notification_layout"


@pytest.mark.parametrize("label", SAMPLES)
def test_source_check_accepts_the_supported_issuer(label):
    sample = SAMPLES[label]

    check_notification_source(
        label, sender=sample.sender, subject=sample.subject, body=text(label)
    )


@pytest.mark.parametrize(
    ("sender", "subject", "code"),
    [
        ("", "alert", "unsupported_notification_issuer"),
        ("a@example.com", "alert", "unsupported_notification_issuer"),
        ("a@nothdfcbank.net", "alert", "unsupported_notification_issuer"),
        (
            "a@hdfcbank.net.example.com",
            "alert",
            "unsupported_notification_issuer",
        ),
        (
            '"alerts@hdfcbank.net" <a@example.com>',
            "alert",
            "unsupported_notification_issuer",
        ),
        ("a@hdfcbank.net", "Hello", "unsupported_notification_subject"),
        ("a@hdfcbank.net", "Your KYC update", "kyc_notice"),
    ],
)
def test_source_check_rejects_other_senders_and_subjects(
    sender, subject, code
):
    with pytest.raises(EmailReaderError) as raised:
        check_notification_source(
            _HDFC, sender=sender, subject=subject, body="Notice"
        )

    assert raised.value.code == code


def test_labels_are_exact_and_only_hdfc_layouts_are_shared():
    with pytest.raises(EmailReaderError, match="unsupported_notification"):
        extract_notification("bank/icici", text(_ICICI))

    assert notification_template("Bank/Other") is None
    assert notification_template(None) is None
    templates = {label: notification_template(label) for label in SAMPLES}
    assert len(templates) == 8
    assert len({id(value) for value in templates.values()}) == 7


def test_sbi_credit_by_is_the_sender_and_sender_bank_is_not():
    body = (
        "Your account has been credited for NEFT received\n"
        "Credited to your A/c\tXX0000\nAmount (INR)\t500.25\n"
        "UTR No.\tTEST000001\nDate\t01/02/2026\n"
        "By\tEXAMPLE EMPLOYER\nSender Bank\tEXAMPLE BANK"
    )
    result = extract_notification(_SBI_NEFT, body)
    assert result["description"] == "EXAMPLE EMPLOYER"
    assert result["account_reference"] == "XX0000"
    assert result["direction"] == "credit"
    assert result["transaction_date"] == "2026-02-01"
    assert failure(_SBI_NEFT, body.replace("By\tEXAMPLE EMPLOYER", "")) == (
        "unrecognized_notification_layout"
    )


def test_sbi_outgoing_uses_source_account_not_beneficiary():
    body = (
        "NEFT transaction\nA/c debited\tXX0000\nDate\t31/12/26\n"
        "UTR No\tTEST000001\nBeneficiary name\tEXAMPLE PAYEE\n"
        "Beneficiary A/c No\tXX1111\nAmount remitted\tINR 1,200.00"
    )
    result = extract_notification(_SBI_NEFT, body)
    assert result["direction"] == "debit"
    assert result["account_reference"] == "XX0000"
    assert result["reference_number"] == "TEST000001"
    assert result["description"] == "EXAMPLE PAYEE"
    assert result["amount"] == "1200.00"
    assert result["transaction_date"] == "2026-12-31"
    assert result["source_comments"] == "NEFT"
    assert (
        failure(_SBI_NEFT, body + "\n" + body)
        == "ambiguous_notification_event"
    )
    assert failure(_SBI_NEFT, body.replace("A/c debited", "A/c")) == (
        "unrecognized_notification_layout"
    )


def test_sbi_confirmation_is_not_an_incoming_credit():
    body = (
        "NEFT transaction has been credited to beneficiary bank\n"
        "UTR No\tTEST000001\nDate\t31/12/2026\n"
        "Beneficiary Name\tEXAMPLE PAYEE\nAmount credited\tINR 500.00"
    )
    with pytest.raises(NotificationExcludedError) as exc:
        extract_notification(_SBI_NEFT, body)
    assert exc.value.code == "beneficiary_credit_confirmation"
    assert failure(_SBI_NEFT, body + "\n" + text(_SBI_NEFT)) == (
        "ambiguous_notification_event"
    )


@pytest.mark.parametrize(
    ("body", "description"),
    [
        (
            "Your A/c XX0000 debited INR 500.00 on 31/12/26 transferred "
            "to EXAMPLE PAYEE. Avl Balance INR 1,234.00.",
            "EXAMPLE PAYEE",
        ),
        (
            "Your A/c XX0000 has debit by transfer of Rs.500.00 on "
            "31/12/26. Bal Rs.1,234.00.",
            "debit by transfer",
        ),
    ],
)
def test_sbi_transfer_ignores_balance(body, description):
    result = extract_notification(_SBI_NEFT, body)
    assert result["description"] == description
    assert result["running_balance"] is None
    assert result["amount"] == "500.00"
    assert result["direction"] == "debit"
    assert result["source_comments"] is None
    assert result["transaction_date"] == "2026-12-31"
    assert (
        failure(_SBI_NEFT, body + "\n" + body)
        == "ambiguous_notification_event"
    )


@pytest.mark.parametrize("label", [_SBI, _SBI_NEFT])
def test_sbi_standing_instruction_under_either_label(label):
    body = (
        "AC XX0000 debited for SI fund transfer Rs.500.00 to "
        "AC XX1111 on 31.12.26 Ref No. 00000001 by SBI."
    )
    result = extract_notification(label, body)
    assert result["description"] == "AC XX1111"
    assert result["transaction_date"] == "2026-12-31"
    assert result["reference_number"] == "00000001"
    assert result["source_comments"] == "Standing instruction"
    assert result["amount"] == "500.00"
    assert result["direction"] == "debit"
    assert extract_notification(label, text(_SBI)) == expected_body(
        SAMPLES[_SBI]
    )


def test_sbi_plain_only_credit_requires_bounded_sender():
    body = (
        "NEFT credit received Credited to your A/c XX0000 Amount INR 123.45 "
        "UTR No. TEST000001 Date 01/02/2026 By EXAMPLE SENDER Sender Bank EXAMPLE"
    )
    result = extract_notification(_SBI_NEFT, body)
    assert result["direction"] == "credit"
    assert result["description"] == "EXAMPLE SENDER"
    assert result["account_reference"] == "XX0000"
    assert result["reference_number"] == "TEST000001"
    assert result["amount"] == "123.45"
    assert failure(_SBI_NEFT, body.split(" Sender Bank")[0]) == (
        "unrecognized_notification_layout"
    )
    assert (
        failure(_SBI_NEFT, body + " " + body) == "ambiguous_notification_event"
    )


def test_sbi_transfer_cannot_use_balance_as_payee():
    body = "A/c XX0000 debited INR 50 on 01/02/26 transferred to Avl Balance INR 100."
    assert failure(_SBI_NEFT, body) == "unrecognized_notification_layout"


def test_sbi_subject_validation_still_rejects_unrelated_messages():
    with pytest.raises(EmailReaderError) as exc:
        check_notification_source(
            _SBI_NEFT,
            sender=SAMPLES[_SBI_NEFT].sender,
            subject="Newsletter",
            body=text(_SBI_NEFT),
        )
    assert exc.value.code == "unsupported_notification_subject"
