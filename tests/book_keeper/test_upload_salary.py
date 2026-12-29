"""Upload invented slips to a mock. Nothing here can reach S3."""

from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from book_keeper.upload_salary import Slip, main
from tests.book_keeper.investment_samples import render_pdf
from tests.book_keeper.salary_samples import PRIVATE, salary_pages


class Bucket:
    def __init__(self, stored=(), error=None):
        self.stored, self.error, self.calls = set(stored), error, []

    def put_object(self, **request):
        self.calls.append(request)
        code = self.error or (
            "PreconditionFailed" if request["Key"] in self.stored else None
        )
        if code:
            raise ClientError({"Error": {"Code": code}}, "PutObject")
        self.stored.add(request["Key"])


@pytest.fixture
def folder(tmp_path):
    for name, month in (
        ("1_Payslip_X", "May 2025"),
        ("PaySlip2", "June 2025"),
    ):
        path = tmp_path / "year" / f"{name}.pdf"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(render_pdf(salary_pages(month=month)))
    # Other private files in the folder are never opened.
    (tmp_path / "year" / "insurance.pdf").write_bytes(b"not a pdf")
    return tmp_path


def run(folder, bucket, *arguments):
    return main([str(folder), *arguments], client_factory=lambda: bucket)


def test_nothing_is_uploaded_by_default(folder, capsys):
    bucket = Bucket()
    assert run(folder, bucket, "--bucket", "b") == 0
    assert not bucket.calls
    printed = capsys.readouterr().out
    assert printed.splitlines() == [
        "FY202526 2025-05 would_upload",
        "FY202526 2025-06 would_upload",
        "would_upload: 2",
    ]
    assert not [value for value in PRIVATE if value in printed]


def test_files_keep_their_names_and_are_never_replaced(folder, capsys):
    bucket = Bucket(stored=["pfin-sourab/salary/FY202526/1_Payslip_X.pdf"])
    assert run(folder, bucket, "--bucket", "b", "--apply") == 0
    assert [call["Key"] for call in bucket.calls] == [
        "pfin-sourab/salary/FY202526/1_Payslip_X.pdf",
        "pfin-sourab/salary/FY202526/PaySlip2.pdf",
    ]
    for call in bucket.calls:
        assert (call["Bucket"], call["IfNoneMatch"]) == ("b", "*")
        assert call["Body"].startswith(b"%PDF")
        assert "Metadata" not in call
    assert capsys.readouterr().out.splitlines()[:2] == [
        "FY202526 2025-05 already_stored",
        "FY202526 2025-06 uploaded",
    ]


def test_refused_files_are_listed_and_not_uploaded(folder, capsys):
    year = folder / "year"
    (year / "payslip_image.pdf").write_bytes(render_pdf([[]]))
    (year / "payslip_other.pdf").write_bytes(render_pdf([["Other"]]))
    (year / "payslip_broken.pdf").write_bytes(b"broken")
    (folder / "PaySlip2.pdf").write_bytes(
        render_pdf(salary_pages(month="July 2025"))
    )
    bucket = Bucket()
    assert run(folder, bucket, "--bucket", "b", "--apply") == 1
    assert [call["Key"] for call in bucket.calls] == [
        "pfin-sourab/salary/FY202526/1_Payslip_X.pdf"
    ]
    refused = [
        line.split()[1:]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("refused ")
    ]
    assert sorted(refused) == [
        ["no_text", "payslip_image.pdf"],
        ["repeated_name", "PaySlip2.pdf"],
        ["repeated_name", "PaySlip2.pdf"],
        ["unknown_layout", "payslip_other.pdf"],
        ["unreadable_pdf", "payslip_broken.pdf"],
    ]


def test_an_upload_error_stops_the_run(folder):
    bucket = Bucket(error="AccessDenied")
    with pytest.raises(SystemExit, match="AccessDenied"):
        run(folder, bucket, "--bucket", "b", "--apply")
    assert len(bucket.calls) == 1


@pytest.mark.parametrize("arguments", [["--apply"], ["--bucket"]])
def test_incomplete_arguments_are_refused(folder, arguments):
    with pytest.raises(SystemExit):
        run(folder, Bucket(), *arguments)


def test_an_empty_folder_is_reported(tmp_path, capsys):
    assert run(tmp_path, Bucket()) == 1
    assert capsys.readouterr().out == "no slips\n"


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        ("2025-03", "FY202425"),
        ("2025-04", "FY202526"),
        ("2099-12", "FY209900"),
    ],
)
def test_the_folder_is_the_financial_year(month, expected):
    slip = Slip(Path("other/Slip.pdf"), b"", month)
    assert slip.key == f"pfin-sourab/salary/{expected}/Slip.pdf"
