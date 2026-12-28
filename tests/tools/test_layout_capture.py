"""Prove on synthetic documents that captured layouts hide their contents."""

import importlib.util
import json
import random
import re
import sys
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "layout_capture", ROOT / "tools" / "layout_capture.py"
)
layout_capture = importlib.util.module_from_spec(_SPEC)
sys.modules["layout_capture"] = layout_capture
_SPEC.loader.exec_module(layout_capture)

PASSWORD = "synthetic-password"
HOLDER = "Zyntharia Quillfeather"
CLIENT = "QX7391"
ISIN = "INE482K01937"
AMOUNT = "48,273.91"
ACCOUNT = "7306184295"
SECRETS = (HOLDER, *HOLDER.split(), CLIENT, ISIN, AMOUNT, ACCOUNT)


@pytest.fixture
def masker():
    return layout_capture.Masker(
        layout_capture.ALLOWLIST.read_text(encoding="utf-8")
    )


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run the command and return its exit code, console text and output."""
    output = tmp_path / "layouts"
    monkeypatch.setattr(layout_capture, "OUTPUT", output)
    monkeypatch.delenv("STATEMENT_PASSWORDS", raising=False)

    def execute(name, content, family="funds_ledger"):
        source = tmp_path / name
        source.write_bytes(content)
        code = layout_capture.main([family, str(source)])
        console = "".join(capsys.readouterr())
        files = sorted(output.glob("*")) if output.exists() else []
        text = files[-1].read_text(encoding="utf-8") if files else ""
        return code, console, text

    return execute


def make_pdf(*, encrypt=False, extra_rows=()):
    """Draw a holder line above a ruled three-column table."""
    rows = [
        ("Date", "Particulars", "Balance"),
        ("05-01-2026", f"{HOLDER} {ISIN}", AMOUNT),
        ("06-01-2026", "", AMOUNT),
        *extra_rows,
    ]
    drawing = []
    for y in range(len(rows) + 1):
        drawing.append(f"50 {700 - 20 * y} m 500 {700 - 20 * y} l S")
    for x in (50, 150, 380, 500):
        drawing.append(f"{x} 700 m {x} {700 - 20 * len(rows)} l S")

    def write(x, y, text):
        drawing.append(f"BT /F1 9 Tf {x} {y} Td ({text}) Tj ET")

    write(50, 760, f"Client: {HOLDER}")
    write(50, 740, f"Account No {ACCOUNT}")
    write(300, 740, CLIENT)
    for index, row in enumerate(rows):
        for x, value in zip((55, 155, 385), row):
            write(x, 686 - 20 * index, value)

    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    stream = DecodedStreamObject()
    stream.set_data("\n".join(drawing).encode("ascii"))
    page.replace_contents(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    writer.add_metadata({"/Title": HOLDER, "/Author": CLIENT})
    if encrypt:
        writer.encrypt(PASSWORD, algorithm="AES-256")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


HTML = f"""<html><head><title>{HOLDER}</title><style>.{CLIENT}{{}}</style>
</head><body><!-- {ISIN} --><p>Dear {HOLDER},</p>
<a href="https://example.test/{ACCOUNT}" title="{HOLDER}">{CLIENT}</a>
<table data-owner="{HOLDER}"><tr><th>Scheme</th><th>Folio No</th><th>NAV</th>
</tr><tr><td colspan="1">{HOLDER}<br>Fund</td><td></td><td>{AMOUNT}</td></tr>
<tr><td><img src="{CLIENT}.png" alt="{HOLDER}"></td><td>{ACCOUNT}
<td><table><tr><td>Units: {AMOUNT}</td></tr></table></td></tr></table>
<script>var client = "{CLIENT}";</script></body></html>""".encode()


def assert_hidden(text):
    for secret in SECRETS:
        assert secret.casefold() not in text.casefold()


def test_pdf_layout_keeps_headings_and_geometry(run):
    code, console, text = run(f"{CLIENT}.pdf", make_pdf())

    assert code == 0
    assert_hidden(text + console)
    assert "pages: 1" in text
    assert "rows=3 column_edges=[50, 150, 380, 500]" in text
    assert "Date | Particulars | Balance" in text
    assert "99-99-9999 | XXXXXXXXX XXXXXXXXXXXX XXX999X99999 | 99,999.99" in (
        text
    )
    assert "99-99-9999 | <blank> | 99,999.99" in text
    assert "XXXXXX: XXXXXXXXX XXXXXXXXXXXX" in text
    assert "XXXXXXX XX 9999999999 | [300-" in text


def test_html_layout_keeps_blank_cells_and_drops_attributes(run):
    code, console, text = run(f"{CLIENT}.html", HTML, "coin")

    assert code == 0
    assert_hidden(text + console)
    shape = [line.strip() for line in text.splitlines()]
    start = shape.index("table 1")
    assert shape[start:] == [
        "table 1",
        *("row", "th", "Scheme", "th", "Folio No", "th", "NAV"),
        *("row", "td colspan=1", "XXXXXXXXX XXXXXXXXXXXX / XXXX"),
        *("td", "<blank>", "td", "99,999.99"),
        *("row", "td", "<image>", "td", "9999999999"),
        *("td", "table 2", "row", "td", "XXXXX: 99,999.99"),
    ]


def test_encrypted_pdf_uses_the_email_reader_passwords(run, monkeypatch):
    content = make_pdf(encrypt=True)
    assert run("a.pdf", content)[:2] == (1, "Failed: no_matching_password\n")

    monkeypatch.setenv(
        "STATEMENT_PASSWORDS",
        json.dumps({"A": "wrong", "B": [PASSWORD, "statements/x"]}),
    )
    code, console, text = run("a.pdf", content)
    assert code == 0
    assert PASSWORD not in console + text
    assert "Date | Particulars | Balance" in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Debit", "XXXXX"),
        ("Quantity\nTotal", "XXXXXXXX / XXXXX"),
        ("Annexure A", "XXXXXXXX X"),
        ("", "<blank>"),
        ("Mark Price", "XXXX XXXXX"),
        ("Price Mark", "XXXXX XXXX"),
        ("O'Price", "X'XXXXX"),
        ("A Price", "X XXXXX"),
        ("Client: Price", "XXXXXX: XXXXX"),
        ("AB12 Price", "XX99 XXXXX"),
        ("Client AB12 Price", "XXXXXX XX99 XXXXX"),
        ("Mark\nPrice", "XXXX / XXXXX"),
        ("Client: Mark\nPrice", "XXXXXX: XXXX / XXXXX"),
        ("Client: Mark\nDate: 05", "XXXXXX: XXXX / XXXX: 99"),
        # Other scripts, numerals and glyphs that cannot be classified.
        ("राम ४५", "XXX 99"),
        ("Prıce", "XXXXX"),
        ("Price\u0301", "XXXXXX"),
        ("Mark\u200bPrice", "XXXX?XXXXX"),
        ("\ue001\ue002", "??"),
        ("(cid:17)", "(XXX:99)"),
    ],
)
def test_uncertain_text_is_masked(masker, text, expected):
    assert masker.mask(text) == expected


def test_random_text_hides_even_listed_words(masker):
    """Only mask characters survive in data, even with known headings."""
    generator = random.Random(20261228)
    pieces = [*SECRETS, "Price", "Date", "Total", "A", ":", "\n", " ", "/"]
    pieces += ["é", "Ⅳ", "½", "٣", "\u200b", "\ue001", "₹", "-", "\t"]
    for _ in range(20_000):
        text = "".join(generator.choices(pieces, k=generator.randint(1, 9)))
        masked = masker.mask(text)
        if masked == "<blank>":
            continue
        for word in re.findall(r"[^\W\d_]+", masked):
            assert set(word) == {"X"}
        assert set(re.findall(r"\d", masked)) <= {"9"}
        assert all(c.isascii() or c == "₹" for c in masked)
        assert_hidden(masked)


def test_allowlist_rejects_numbers():
    with pytest.raises(layout_capture.CaptureError, match="invalid_allowlist"):
        layout_capture.Masker("date | form 16")


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        (f"{CLIENT}.pdf", f"not a pdf {HOLDER}".encode(), "invalid_pdf"),
        (f"{CLIENT}.eml", HOLDER.encode(), "unsupported_file_type"),
    ],
)
def test_failures_print_only_a_reason_code(run, name, content, reason):
    assert run(name, content) == (1, f"Failed: {reason}\n", "")


def test_unexpected_error_does_not_print_its_message(run, monkeypatch):
    def fail(*args):
        raise RuntimeError(HOLDER)

    monkeypatch.setattr(layout_capture, "describe_html", fail)
    assert run("a.html", HTML) == (1, "Failed: capture_failed\n", "")


def test_invalid_arguments_and_missing_files_are_not_repeated(
    capsys, tmp_path
):
    for arguments in ([CLIENT, HOLDER], ["cas", "a.pdf", HOLDER]):
        with pytest.raises(SystemExit):
            layout_capture.main(arguments)
    missing = tmp_path / f"{CLIENT}.pdf"
    assert layout_capture.main(["cas", str(missing)]) == 1
    console = "".join(capsys.readouterr())
    assert_hidden(console)
    assert console.endswith("Failed: file_unavailable\n")


def test_results_are_numbered_and_never_overwritten(run, tmp_path):
    first = run("a.html", b"<p>Date</p>")[2]
    second = run("b.html", b"<p>Balance</p>")[2]
    names = {path.name for path in (tmp_path / "layouts").iterdir()}
    assert names == {"funds_ledger-1.txt", "funds_ledger-2.txt"}
    assert "XXXX" in first and "XXXXXXX" in second


def test_output_folder_is_ignored_by_git():
    assert layout_capture.OUTPUT == ROOT / "tmp" / "layouts"
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/tmp/" in ignored


def test_pdf_header_words_in_data_are_hidden(run):
    repeated = ("Date", "Particulars", "Balance")
    code, console, layout = run(
        "a.pdf",
        make_pdf(extra_rows=(repeated, ("Fund", "Market Fund", "NAV"))),
    )
    assert code == 0
    assert layout.count("Date | Particulars | Balance") == 1
    assert "XXXX | XXXXXXXXXXX | XXXXXXX" in layout
    assert "XXXX | XXXXXX XXXX | XXX" in layout
    assert "Fund" not in layout + console


@pytest.mark.parametrize(
    "row",
    [
        "<td>Date</td><td>Particulars</td><td>Balance</td>",
        "<th>Date</th><th>Market Fund</th><th>Balance</th>",
        "<th>Date</th><th>Particulars</th><th>Balance</th><th></th>",
        "<th>Date</th><th>Particulars</th><td>Balance</td>",
        "<th>Date</th><th>Particulars</th><th>Balance</th><th>Fund</th>",
        "<th>Date</th><th>Particulars</th><th>Balance&#64;credit.inr</th>",
    ],
)
def test_html_rejects_partial_or_uncertain_headings(run, row):
    html = f"<table><tr>{row}</tr></table>"
    code, _, layout = run("a.html", html.encode(), "coin")
    assert code == 0
    assert not re.search("date|particulars|balance|fund|credit", layout, re.I)


def test_html_masks_repeated_headings_and_listed_values(run):
    row = "<tr><th>SCHEME</th><th>Folio No</th><th>NAV</th></tr>"
    html = (
        f"<table>{row}{row}<tr><td>Market Fund</td><td></td>"
        "<td>client&#64;credit.inr</td></tr></table><p>Balance</p>"
    )
    code, console, layout = run("a.html", html.encode(), "coin")
    assert code == 0
    assert layout.count("Scheme") == 1 and "SCHEME" not in layout
    assert "XXXXXX XXXX" in layout and "XXXXXX@XXXXXX.XXX" in layout
    assert "<blank>" in layout
    assert not re.search(
        "market|fund|client|credit|balance", layout + console, re.I
    )


def test_parser_warnings_never_echo_text(run, monkeypatch):
    import warnings

    def warn(*args):
        warnings.warn(HOLDER)
        return []

    monkeypatch.setattr(layout_capture, "describe_html", warn)
    with warnings.catch_warnings(record=True) as captured:
        code, console, layout = run("a.html", HTML)
    assert code == 0 and not captured
    assert_hidden(console + layout)
