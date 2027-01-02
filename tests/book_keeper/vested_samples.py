"""Invented Vested emails in the layout of the real ones."""

from email_reader.core.models import EmailBodyPart, EmailContent

SENDER = "no-reply" + chr(64) + "alerts.vestedfinance.com"
FUND = "Sample Growth ETF"


def _page(*blocks):
    return (
        "<html><head><title>Vested Finance</title></head><head></head><body>"
        "<p>Hi Person,</p>"
        + "".join(blocks)
        + "<p>Happy investing!<br>Team Vested</p>"
        "<p>Disclaimer Do not send $5 notes by post.</p></body></html>"
    )


def _list(**fields):
    names = {
        "fund": "Name of Stock/ETF",
        "quantity": "Quantity",
        "amount": "Amount",
        "date": "Transaction Date",
        "etf": "Stock/ETF Name",
        "dividend": "Dividend Amount",
        "payout": "Payout Date",
    }
    items = "".join(
        f"<li><strong>{names[name]}:</strong> {value}</li>"
        for name, value in fields.items()
    )
    return f"<ul>{items}</ul>"


def content(subject, html, sender=SENDER):
    return EmailContent(
        sender,
        "",
        subject,
        "",
        (EmailBodyPart("text/html", html),),
        verified_domains=(sender.rpartition("@")[2].rstrip(">"),),
    )


def order(
    side="buy",
    units="7",
    amount="$140.49",
    price="$20.02",
    when="09:40 pm 12/8/2026 IST",
    name=FUND,
):
    named = f"for {name} " if side == "buy" else ""
    html = _page(
        f"<p>Your {side} order {named}for {amount} has been successfully "
        "completed. You can view the details of this transaction below:</p>",
        _list(
            fund=f"{name}(SMPL)",
            quantity=units,
            amount=f"{amount} ({price}/per share)",
            date=when,
        ),
        "<p>You can review your portfolio for the latest changes.</p>",
    )
    return content(f"Your {name} {side} order is complete ✅", html)


def dividend(amount="$1.5", payout="11/8/2026"):
    html = _page(
        f"<p>You have received a {amount} dividend payout ($0.0937/share) "
        f"for your investment in {FUND}(SMPL).</p><p>Dividend Details:</p>",
        _list(etf=f"{FUND}(SMPL)", dividend=amount, payout=payout),
        "<p>Note - The dividend amount shown above is before tax. The final "
        "amount credited may be lower due to the applicable dividend "
        "withholding tax.</p>",
    )
    return content(f"Your {FUND} dividend payout is here! 💵", html)


def deposit(amount="$1,234.56"):
    html = _page(
        f"<p>{amount} has been successfully deposited into your Vested "
        "account. You can now invest in your favorite US stocks and ETFs.</p>"
    )
    return content(
        f"Your {amount} deposit in US Stocks is successful ✅", html
    )


def recurring(others="", rows=None):
    rows = rows or [
        ("SAMPLE GROWTH E.T.F.", "1.25", "$25", "$19.99"),
        ("Other Fund", "0.5", "$10", "$19.99"),
    ]
    table = "".join(
        f"<tr><td>{n}</td><td>{u}</td><td>{a} ({p}/share)</td></tr>"
        for n, u, a, p in rows
    )
    html = _page(
        f"<p>Your following recurring investments {others}were successfully "
        "completed at 09:05 pm, 12/8/2026 IST</p><table><tr>"
        "<th>Instrument Name</th><th>Quantity</th><th>Amount ($)</th></tr>"
        f"{table}</table>",
        "<p>You can review your updated portfolio for the latest changes.</p>",
    )
    return content("Your SIPs are successfully completed ✅", html)
