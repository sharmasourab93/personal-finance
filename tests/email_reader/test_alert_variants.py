"""Synthetic variants for the notification labels, without mailbox data."""

import pytest

from email_reader.core.errors import (
    EmailReaderError,
    NotificationExcludedError,
)
from email_reader.core.models import EmailBodyPart, EmailContent
from email_reader.file_processor import MailTextProcessor, extract_notification
from email_reader.file_processor.notification_processor import (
    check_notification_source,
)
from notification_samples import FIELDS, SAMPLES

SBI = "Bank/SBI/Transactions"
BANKS = ("Bank/SBI", SBI, "Bank/ICICI")


@pytest.mark.parametrize("label", BANKS)
@pytest.mark.parametrize("mode", ["UPI", "IMPS", "RTGS", "NEFT"])
@pytest.mark.parametrize(
    "direction,preposition", [("credit", "from"), ("debit", "to")]
)
def test_named_transfer(label, mode, direction, preposition):
    body = (
        f"Your A/c XX0000 {direction}ed INR 1,234.50 on 31/12/26 "
        f"via {mode} {preposition} EXAMPLE PERSON Ref No. 000000123456."
    )
    check_notification_source(
        label,
        sender=SAMPLES[label].sender,
        subject=mode,
        body=body,
    )
    assert extract_notification(label, body) == dict.fromkeys(FIELDS) | {
        "transaction_date": "2026-12-31",
        "account_reference": "XX0000",
        "reference_number": "000000123456",
        "amount": "1234.50",
        "currency": "INR",
        "direction": direction,
        "description": "EXAMPLE PERSON",
        "source_comments": mode,
        "institution_code": (
            "icici_bank_account"
            if label == "Bank/ICICI"
            else "sbi_bank_account"
        ),
        "statement_type": "bank_account",
    }
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(label, body + "\n" + body)


@pytest.mark.parametrize("mode", ["NEFT", "RTGS", "IMPS"])
@pytest.mark.parametrize("label", BANKS[:2])
def test_flat_outgoing(label, mode):
    body = (
        f"{mode} transaction A/c debited XX0000 Date 31/12/2026 UTR No "
        "TEST000001 "
        "Beneficiary name EXAMPLE SHOPS Beneficiary A/c No XX1111 "
        "Bank EXAMPLE BANK Amount remitted INR 10.00"
    )
    result = extract_notification(label, body)
    assert result["description"] == "EXAMPLE SHOPS"
    assert result["account_reference"] == "XX0000"
    assert result["direction"] == "debit"
    assert result["source_comments"] == mode
    assert result["reference_number"] == "TEST000001"
    assert result["amount"] == "10.00"
    with pytest.raises(EmailReaderError):
        extract_notification(label, body.replace("EXAMPLE SHOPS ", ""))


def test_flat_outgoing_without_extra_bank_details():
    body = (
        "NEFT transaction A/c debited XX0000 Date 31/12/2026 UTR No "
        "TEST000001 "
        "Beneficiary name EXAMPLE Amount remitted INR 10.00"
    )
    assert extract_notification(SBI, body)["description"] == "EXAMPLE"


@pytest.mark.parametrize("label", BANKS)
def test_atm(label):
    body = "Your A/c XX0000 debited INR 100.00 on 31/12/26 for ATM withdrawal."
    result = extract_notification(label, body)
    assert result["direction"] == "debit"
    assert result["description"] == "ATM withdrawal"
    assert result["source_comments"] == "ATM"


@pytest.mark.parametrize(
    "body",
    [
        "Your A/c XX0000 credited INR 10.00 on 31/12/26 via UPI to EXAMPLE.",
        "Your A/c XX0000 debited INR 10.00 on 31/12/26 via IMPS from EXAMPLE.",
        "Your A/c XX0000 credited INR 10.00 on 31/12/26 via RTGS from .",
        "Your A/c XX0000 credited INR 10.00 on 31/12/26 via UPI from "
        "EXAMPLE. This payment was reversed.",
    ],
)
def test_bad_transfer(body):
    with pytest.raises(EmailReaderError):
        extract_notification(SBI, body)


HDFC = "Bank/HDFC/Update"
CARD = "Bank/HDFC/CCExpense"
SBI_CARD = "Bank/SBI/SBICC/Expenses"
ICICI = "Bank/ICICI"
ICICI_CARD = "Bank/ICICI/ICICI-CC"
SCAPIA = "Bank/Scapia"


def alert(label, subject, text):
    """Exercise HTML normalization and the issuer and subject guard too."""
    content = EmailContent("", "", "", "", (EmailBodyPart("text/html", text),))
    body = MailTextProcessor.notification_text(content)
    check_notification_source(
        label, sender=SAMPLES[label].sender, subject=subject, body=body
    )
    fields = extract_notification(label, body)
    assert tuple(fields) == FIELDS
    assert fields["transaction_date"] == "2026-12-31"
    assert fields["amount"] == "10.00"
    assert fields["currency"] == "INR"
    assert fields["running_balance"] is None
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(label, body + "\n" + body)
    return fields


@pytest.mark.parametrize("label", BANKS[:2])
@pytest.mark.parametrize("mode", ["UPI", "IMPS", "RTGS", "NEFT"])
@pytest.mark.parametrize("sep", ["<br>", " "])
def test_credit_remitter(label, mode, sep):
    body = sep.join(
        [
            f"Your account has been credited for {mode} received",
            "Credited to your A/c: XX0000",
            "Amount: INR 10.00",
            "UTR No.: TEST000001",
            "Date: 31/12/2026",
            "Sent by: EXAMPLE SENDER",
            "Sender Bank IFSC: EXAMPLE",
        ]
    )
    fields = alert(label, mode, body)
    assert fields["description"] == "EXAMPLE SENDER"
    assert fields["direction"] == "credit"
    assert fields["source_comments"] == mode
    assert fields["reference_number"] == "TEST000001"
    with pytest.raises(EmailReaderError):
        extract_notification(
            label, body.replace("<br>", "\n").replace("EXAMPLE SENDER", "")
        )


@pytest.mark.parametrize("label", BANKS[:2])
@pytest.mark.parametrize(
    "body,description,direction,mode,ref",
    [
        (
            "Your A/c XX0000 has a debit by NACH of Rs 10.00 on 31/12/26. "
            "Avl Bal Rs 50.",
            "debit by NACH",
            "debit",
            "NACH",
            None,
        ),
        (
            "Your A/c XX0000 has credit for UPI/TEST/000000000123/0 of Rs "
            "10.00 on 31/12/26.",
            "UPI/TEST/000000000123/0",
            "credit",
            "UPI",
            "000000000123",
        ),
        (
            "Your A/c XX0000 credited INR 10.00 on 31/12/26 -Deposit by "
            "transfer from EXAMPLE. Avl Bal INR 100.",
            "EXAMPLE",
            "credit",
            None,
            None,
        ),
        (
            "Your A/c XX0000 debited INR 10.00 on 31/12/26 -Transferred to "
            "EXAMPLE. Avl Balance INR 100.",
            "EXAMPLE",
            "debit",
            None,
            None,
        ),
        (
            "Your AC XX0000 debited INR 10.00 on 31/12/26 -Towards cash "
            "payment by cheque No.000123. Avl Bal INR 100.",
            "cash payment by cheque",
            "debit",
            None,
            "000123",
        ),
        (
            "AC XX0000 debited for scheduled fund transfer of Rs.10.00 to "
            "EXAMPLE on 31.12.26 Ref TEST000001.",
            "EXAMPLE",
            "debit",
            "Scheduled transfer",
            "TEST000001",
        ),
        (
            "Transaction Status<br>Successful<br>Amount "
            "Rs.10.00<br>Transaction Number 000001<br>Date of Transaction "
            "31.12.26<br>Debit Account XX0000<br>Beneficiary Name "
            "EXAMPLE<br>Beneficiary Account Number XX1111",
            "EXAMPLE",
            "debit",
            None,
            "000001",
        ),
        (
            "The following transaction has been done using your SBI debit "
            "card.<br>Terminal Owner Name EXAMPLE<br>Terminal ID "
            "000000<br>Date Time December 31, 2026, 18:00<br>Transaction "
            "Number 000001<br>Amount (INR) 10.00<br>Last 4 digit of card "
            "XX0000<br>Transaction Type Purchase<br>Channel POS / ECOM",
            "EXAMPLE",
            "debit",
            "POS",
            "000001",
        ),
    ],
)
def test_sbi_bank_variants(label, body, description, direction, mode, ref):
    fields = alert(label, "Transaction alert", body)
    assert fields["description"] == description
    assert fields["direction"] == direction
    assert fields["account_reference"] == "XX0000"
    assert fields["source_comments"] == mode
    assert fields["reference_number"] == ref


@pytest.mark.parametrize("label", [CARD, HDFC])
@pytest.mark.parametrize("card", ["Credit Card ending 0000", "Card XX0000"])
def test_old_card_charge(label, card):
    body = (
        f"Thank you for using your HDFC Bank {card} for Rs. 10.00 at "
        "EXAMPLE SHOP on 31-12-2026 19:30:01. Available balance Rs 200."
    )
    fields = alert(label, "A charge on your credit card without OTP", body)
    assert fields["description"] == "EXAMPLE SHOP"
    assert fields["transaction_time"] == "19:30:01"
    assert fields["direction"] == "debit"
    assert fields["institution_code"] == "hdfc_credit_card"


@pytest.mark.parametrize(
    "body, direction, mode, description",
    [
        (
            "Rs.10.00 has been debited from account XX0000 to VPA "
            "test@example on 31-12-26. Your UPI transaction reference "
            "number is 000001.",
            "debit",
            "UPI",
            "test@example",
        ),
        (
            "Rs.10.00 is debited from your account ending XX0000 towards "
            "VPA test@example (EXAMPLE) on 31-12-26. UPI transaction "
            "reference no.: 000001.",
            "debit",
            "UPI",
            "test@example (EXAMPLE)",
        ),
        (
            "Rs. 10.00 is successfully credited to your account XX0000 by "
            "VPA test@example on 31-12-26. Your UPI transaction reference "
            "number is 000001.",
            "credit",
            "UPI",
            "test@example",
        ),
        (
            "The amount credited/received is INR 10.00 in your account "
            "XX0000 on 31-Dec-2026 on account of NEFT "
            "CR-TEST0000000-EXAMPLE-000001",
            "credit",
            "NEFT",
            "EXAMPLE",
        ),
        (
            "Amount received: INR 10.00<br>Account: XX0000<br>Date: "
            "31-Dec-2026<br>Reference details: RTGS "
            "CR-TEST0000000-EXAMPLE-000001",
            "credit",
            "RTGS",
            "EXAMPLE",
        ),
        (
            "Rs.INR 10.00 has been successfully added to your account "
            "ending XX0000 from NEFT CR-TEST0000000-EXAMPLE-000001 on "
            "31-Dec-2026.",
            "credit",
            "NEFT",
            "EXAMPLE",
        ),
        (
            "Your A/c XX0000 is debited for INR 10.00 on 31-12-26 and A/c "
            "XX1111 is credited. (IMPS Ref No. 000001).",
            "debit",
            "IMPS",
            "A/c XX1111",
        ),
        (
            "INR 10.00 has been debited from your account ending XX0000 on "
            "31-12-26 and credited to the account ending XX1111 via IMPS. "
            "IMPS Reference No: 000001",
            "debit",
            "IMPS",
            "account ending XX1111",
        ),
    ],
)
def test_hdfc_bank(body, direction, mode, description):
    fields = alert(HDFC, "Account update", body)
    assert fields["institution_code"] == "hdfc_bank_account"
    assert fields["statement_type"] == "bank_account"
    assert fields["description"] == description
    assert fields["direction"] == direction
    assert fields["account_reference"] == "XX0000"
    assert fields["reference_number"] == "000001"
    assert fields["source_comments"] == mode
    with pytest.raises(EmailReaderError):
        extract_notification(CARD, body)


@pytest.mark.parametrize(
    "label,body,merchant",
    [
        (
            CARD,
            "Your EXAMPLE bill, set up through e-mandate (auto payment), "
            "has been successfully paid using your HDFC Bank Credit Card "
            "ending 0000. Transaction details: Amount: INR 10.00 Date: "
            "31/12/2026",
            "EXAMPLE bill",
        ),
        (
            SBI_CARD,
            "Your Auto Bill Payment of Rs.10.00 at EXAMPLE against Auto "
            "Bill Pay ID TEST123 has been processed through your credit "
            "card ending with 0000 on 31-12-26.",
            "EXAMPLE",
        ),
        (
            SBI_CARD,
            "Transaction of Rs.10.00 at EXAMPLE against e-mandate (Test ID "
            "- TEST123) registered by you at merchant has been debited to "
            "your SBI credit card ending 0000 on 31-12-26.",
            "EXAMPLE",
        ),
    ],
)
def test_card_bills(label, body, merchant):
    fields = alert(label, "Payment success", body)
    assert fields["direction"] == "debit"
    assert fields["description"] == merchant
    assert fields["account_reference"] == "0000"
    assert fields["reference_number"] is None


@pytest.mark.parametrize(
    "body, mode",
    [
        (
            "You have made an online RTGS payment of Rs. 10.00 towards "
            "EXAMPLE on December 31, 2026 at 6:30 p.m. from your ICICI Bank "
            "savings account XX0000. The transaction ID is TEST000001.",
            "RTGS",
        ),
        (
            "You have made an online IMPS payment of Rs 10.00 towards "
            "EXAMPLE for December 31, 2026 at 6:30 PM from your ICICI Bank "
            "savings account XX0000. The transaction ID is TEST000001.",
            "IMPS",
        ),
        (
            "You have made a payment of &#x20b9; 10.00 using iMobile Pay "
            "towards EXAMPLE from your account XX0000. The payment was "
            "initiated through transaction ID : TEST000001 on December 31, "
            "2026 at 18:30 hours.",
            "iMobile Pay",
        ),
        (
            "You have made an online payment of INR 10.00 towards EXAMPLE "
            "from your account XX0000 on December 31, 2026 at 18:30 hours. "
            "The transaction ID is TEST000001.",
            "online",
        ),
    ],
)
def test_icici_online_payment(body, mode):
    fields = alert(ICICI, "Transaction alert", body)
    assert fields["description"] == "EXAMPLE"
    assert fields["direction"] == "debit"
    assert fields["source_comments"] == mode
    assert fields["transaction_time"] == "18:30"
    assert fields["reference_number"] == "TEST000001"


@pytest.mark.parametrize(
    "label,body,mode",
    [
        (
            ICICI_CARD,
            "We have received payment of INR 10.00 on your ICICI Bank "
            "credit card account 1111 XXXX XXXX 0000 on 31-Dec-2026.",
            None,
        ),
        (
            ICICI_CARD,
            "The reversal of INR 10.00 has been done on your ICICI Bank "
            "credit card 0000 on December 31, 2026.",
            None,
        ),
        (
            ICICI_CARD,
            "Payment of INR 10.00 towards ICICI Bank credit card 0000 has "
            "been received through UPI on December 31, 2026.",
            "UPI",
        ),
        (
            SCAPIA,
            "We received your credit card bill payment. Payment "
            "details:<br>Card: Federal Bank XXXX-0000<br>Amount Paid: "
            "&#8377;10.00<br>Paid via: UPI<br>Payment Time: 31 Dec 2026 "
            "19:30:30<br>Processing Time: 01 Jan 2027 02:30:00",
            "UPI",
        ),
    ],
)
def test_confirmed_card_credit(label, body, mode):
    fields = alert(label, "Credit card update", body)
    assert fields["direction"] == "credit"
    assert fields["source_comments"] == mode
    assert fields["account_reference"] == "0000"
    assert fields["statement_type"] == "credit_card"


@pytest.mark.parametrize(
    "label,body",
    [
        (
            SBI,
            "Scheduled fund transfer of Rs.10 to EXAMPLE is due on 31.12.26.",
        ),
        (
            HDFC,
            "Upcoming e-mandate of INR 10. Amount will be debited from your "
            "HDFC Bank credit card ending 0000 on 31/12/2026.",
        ),
    ],
)
def test_future_debit_is_excluded(label, body):
    with pytest.raises(NotificationExcludedError, match="payment_reminder"):
        extract_notification(label, body)


@pytest.mark.parametrize(
    "subject,body",
    [
        (
            "Your refund is processed",
            "Refund received!<br>Amount INR 10<br>Merchant EXAMPLE",
        ),
        (
            "Your repayment is successful",
            "Repayment successful! We received your payment of INR 10.",
        ),
    ],
)
def test_undated_scapia_fails_closed(subject, body):
    check_notification_source(
        SCAPIA, sender=SAMPLES[SCAPIA].sender, subject=subject, body=body
    )
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        extract_notification(SCAPIA, body)


@pytest.mark.parametrize("sep", ["<br>&#8204;<br>", " "])
def test_scapia_purchase(sep):
    text = sep.join(
        [
            "Your transaction was successful!",
            "Your payment on 31-12-2026 at 3:15 PM using your Scapia Federal "
            "Credit Card ending in 0000 has been successfully processed.",
            "Amount",
            "&#8377;10.00",
            "Merchant",
            "EXAMPLE SHOP",
        ]
    )
    fields = alert(SCAPIA, "Transaction successful", text)
    assert fields["description"] == "EXAMPLE SHOP"
    assert fields["transaction_time"] == "15:15"
    assert fields["direction"] == "debit"


@pytest.mark.parametrize(
    "label,subject,reason",
    [
        (SCAPIA, "Credit card statement for December", "account_statement"),
        (SBI_CARD, "Login alert for card account", "account_login"),
    ],
)
def test_subject_exclusion(label, subject, reason):
    with pytest.raises(NotificationExcludedError, match=reason):
        check_notification_source(
            label, sender=SAMPLES[label].sender, subject=subject, body="Notice"
        )


def test_mixed_and_incomplete_alerts():
    reversal = (
        "The reversal of INR 10 has been done on your ICICI Bank credit "
        "card 0000 on December 31, 2026."
    )
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(
            ICICI_CARD, SAMPLES[ICICI_CARD].content + reversal
        )
    body = (
        "NEFT transaction A/c debited: XX0000 Date: 31/12/2026 UTR No.: "
        "TEST000001 Beneficiary Name: EXAMPLE Beneficiary A/c No.: XX1111 "
        "Bank IFSC: TEST0000000 Amount remitted: INR 10.00"
    )
    assert extract_notification(SBI, body)["description"] == "EXAMPLE"
    for bad in [
        body.replace("EXAMPLE", ""),
        body.replace("XX1111", "unknown"),
    ]:
        with pytest.raises(EmailReaderError):
            extract_notification(SBI, bad)


@pytest.mark.parametrize(
    "body,description,channel",
    [
        (
            "Multi Option Dep (FD) of Rs 10.00 created on 31/12/26 by "
            "auto sweep out of your SB A/c XX0000. Avl SB Bal Rs 20.",
            "Multi Option Dep (FD)",
            "AUTO SWEEP",
        ),
        (
            "Thx for INB txn of Rs10.00 frm A/c XX0000 to EXAMPLE."
            "Ref#TEST000001 on 31Dec26.",
            "EXAMPLE",
            "INB",
        ),
        (
            "Thx for INB txn of Rs.10.00 frm A/c XX0000 "
            "Ref# TEST000001 on 31Dec26.",
            "INB txn",
            "INB",
        ),
        (
            "Your AC XX0000 debited INR 10.00 on 31/12/26 "
            "-Service Charge Dr. Avl Bal INR 20.",
            "Service Charge Dr",
            None,
        ),
    ],
)
@pytest.mark.parametrize("label", BANKS[:2])
def test_sbi_account_receipts(label, body, description, channel):
    fields = alert(label, "Transaction acknowledgement", body)
    assert fields["description"] == description
    assert fields["direction"] == "debit"
    assert fields["source_comments"] == channel
    assert fields["account_reference"] == "XX0000"


def test_sbi_pos_html_ampersand():
    fields = alert(
        SBI,
        "Debit card transaction alert",
        "The following transaction has been done using your SBI debit card."
        "<br>Terminal Owner Name EXAMPLE<br>Terminal ID 000001<br>"
        "Date &amp; Time December 31, 2026, 19:00<br>"
        "Transaction Number 000001<br>Amount (INR) 10.00<br>"
        "Last 4 digit of card XX0000<br>Transaction Type Purchase<br>"
        "Channel POS / ECOM",
    )
    assert fields["transaction_time"] == "19:00"
    assert fields["description"] == "EXAMPLE"
    assert fields["direction"] == "debit"


@pytest.mark.parametrize(
    "body,mode,description",
    [
        (
            "Rs.10.00 has been successfully credited to your HDFC Bank "
            "account ending in 0000.<br>Transaction details:<br>"
            "a. Date: 31-12-26<br>b. Sender: EXAMPLE (VPA: test@example)<br>"
            "c. UPI Reference No.: 000001",
            "UPI",
            "EXAMPLE",
        ),
    ],
)
def test_hdfc_credit_variants(body, mode, description):
    fields = alert(HDFC, "Account update", body)
    assert fields["description"] == description
    assert fields["source_comments"] == mode
    assert fields["direction"] == "credit"
    assert fields["reference_number"] == "000001"
    assert fields["statement_type"] == "bank_account"


def test_statement_rewards_do_not_mask_a_payment():
    notice = "Your credit card statement for December. Total amount due. Rewards received."

    def check(body):
        check_notification_source(
            SCAPIA,
            sender=SAMPLES[SCAPIA].sender,
            subject="Credit card statement for December",
            body=body,
        )
        extract_notification(SCAPIA, body)

    with pytest.raises(NotificationExcludedError, match="account_statement"):
        check(notice)
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        check(notice + " Your transaction was successful!")


def test_hdfc_beneficiary_confirmation():
    body = (
        "RTGS transaction with reference number TEST000001 for INR 10.00 "
        "has been credited to the beneficiary account number XX0000."
    )
    with pytest.raises(
        NotificationExcludedError, match="beneficiary_credit_confirmation"
    ):
        extract_notification(HDFC, body)
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(HDFC, body + " " + body)


def test_icici_savings_transfer_under_card_child_label():
    body = (
        "You have made an online RTGS payment of Rs. 10.00 towards "
        "EXAMPLE on December 31, 2026 at 6:30 p.m. from your ICICI Bank "
        "savings account XX0000. The transaction ID is TEST000001."
    )
    fields = alert(ICICI_CARD, "RTGS transaction", body)
    assert fields == extract_notification(ICICI, body)
    assert fields["institution_code"] == "icici_bank_account"
    assert fields["statement_type"] == "bank_account"
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(ICICI_CARD, body + SAMPLES[ICICI_CARD].content)


def test_yono_and_cash_deposit():
    yono = alert(
        "Bank/SBI",
        "Transaction processed successfully",
        "YONO. Ref. No. is 000001 for transaction of Rs. 10.00 "
        "from A/c ending 0000 to EXAMPLE AC on 31-Dec-26 at 19:30.",
    )
    assert yono["direction"] == "debit"
    assert yono["description"] == "EXAMPLE"
    assert yono["reference_number"] == "000001"
    cash = alert(
        SBI,
        "Transaction alert",
        "A/c XX0000 credited INR 10.00 on 31/12/26 "
        "-Deposit of Cash at TEST000001 CDM. Avl Bal INR 20.",
    )
    assert cash["direction"] == "credit"
    assert cash["source_comments"] == "CDM"


@pytest.mark.parametrize(
    "label,notice,reason",
    [
        (
            SBI,
            "Hold for Rs.10.00 has been removed from account No. XX0000.",
            "account_hold",
        ),
        (SBI, "Hold for INR 10 created in deposit AC XX0000.", "account_hold"),
        (
            SBI,
            "SI of Rs.10.00 to EXAMPLE is cancelled as requested by you.",
            "scheduled_transfer",
        ),
        (
            "Bank/SBI",
            "Fund transfer of Rs.10.00 to EXAMPLE successfully scheduled "
            "for execution.",
            "scheduled_transfer",
        ),
        (
            SBI,
            "Thank you for the transaction done today. Share your feedback.",
            "feedback_request",
        ),
        (
            HDFC,
            "You have successfully accepted the terms & conditions "
            "of using the service.",
            "account_notice",
        ),
        (
            HDFC,
            "Your relationship manager has changed. A service manager "
            "will be assigned.",
            "account_notice",
        ),
        (
            ICICI_CARD,
            "We have changed the settings on your ICICI Bank Credit Card.",
            "card_settings",
        ),
        (
            ICICI_CARD,
            "We have blocked your ICICI Bank credit card.",
            "card_blocked",
        ),
    ],
)
def test_notice_does_not_hide_unknown_movement(label, notice, reason):
    with pytest.raises(NotificationExcludedError, match=reason):
        extract_notification(label, notice)
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        extract_notification(
            label, notice + " INR 10 was debited by an unknown method."
        )


@pytest.mark.parametrize(
    "label,body",
    [
        (
            SBI,
            "Your AC XX0000 debited INR 10.00 on 31/12/26 "
            "-Pending. Avl Bal INR 20.",
        ),
        (
            SBI,
            "Multi Option Dep (FD) of Rs 10.00 created on 31/12/26 "
            "by auto sweep of your SB A/c XX0000.",
        ),
        (
            HDFC,
            "Amount deducted of Rs. 10 from your HDFC Bank A/c XX0000 "
            "for NEFT transaction via online banking.",
        ),
        (
            HDFC,
            "You accepted the terms and conditions of using the service. "
            "An amount of INR 10 was deducted.",
        ),
    ],
)
def test_unclear_or_undated_activity_needs_review(label, body):
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        extract_notification(label, body)


def test_service_notice_requires_body_evidence():
    body = (
        "A relationship manager has moved. A service manager "
        "will be assigned."
    )
    check_notification_source(
        HDFC,
        sender=SAMPLES[HDFC].sender,
        subject="Your service relationship manager details",
        body=body,
    )
    with pytest.raises(NotificationExcludedError, match="account_notice"):
        extract_notification(HDFC, body)
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        extract_notification(HDFC, "Unknown service notice")


@pytest.mark.parametrize(
    "notice,reason",
    [
        (
            "Your TDR/STDR No XX0000 dated 01/01/26 maturing on 31/12/26 "
            "will be renewed.",
            "term_deposit_maturity",
        ),
        (
            "TDR/STDR No XX0000 for INR 10.00 has been created on 31/12/2026.",
            "term_deposit_created",
        ),
        ("Cheque book has been issued in A/c No. XX0000.", "account_notice"),
        (
            "On your request, changes/modification in e-mail address of "
            "account XX0000 have been done.",
            "account_notice",
        ),
    ],
)
@pytest.mark.parametrize("label", BANKS[:2])
def test_sbi_non_payment_notices(label, notice, reason):
    with pytest.raises(NotificationExcludedError, match=reason):
        extract_notification(label, notice)
    with pytest.raises(
        EmailReaderError, match="unrecognized_notification_layout"
    ):
        extract_notification(
            label, notice + " INR 10.00 was debited by an unknown method."
        )


@pytest.mark.parametrize(
    "text",
    [
        "TDS of INR 10.00 deducted for interest paid on A/c No XX0000.",
        "Clearing credit Rs.10.00 to your A/c No XX0000 by Cheque 000001 "
        "dated 31/12/26 drawn on EXAMPLE. Avl Bal Rs 20.",
    ],
)
def test_sbi_missing_transaction_date(text):
    with pytest.raises(EmailReaderError, match="missing_notification_date"):
        extract_notification(SBI, text)
    with pytest.raises(EmailReaderError, match="ambiguous_notification_event"):
        extract_notification(
            SBI, text + " A/c XX0000 debited INR 10 on 31/12/26."
        )
