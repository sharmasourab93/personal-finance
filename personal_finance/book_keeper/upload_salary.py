"""Check salary slips on this computer and upload them under their own names.

Each financial year has its own folder, such as FY202526 for April 2025 to
March 2026.

Run it from ``personal_finance/``. Without ``--apply`` it uploads nothing::

    python -m book_keeper.upload_salary FOLDER
    python -m book_keeper.upload_salary FOLDER --bucket NAME --apply

It opens only PDFs with "payslip" in their name. A slip that BookKeeper would
refuse is not uploaded. The output has months and reason codes only, but a
refused file is named so that it can be found. Do not share that output.
"""

import argparse
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from book_keeper.statement_readers.exceptions import (
    StatementValidationError,
)
from book_keeper.statement_readers.models.statement_context import (
    StatementContext,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.pdf.pdf_document_reader import (
    PdfDocumentReader,
)
from book_keeper.statement_readers.readers.salary_slip import SalarySlipReader

PREFIX = "pfin-sourab/salary/"


@dataclass(frozen=True, repr=False)
class Slip:
    path: Path
    content: bytes
    month: str | None
    reason: str | None = None

    @property
    def key(self) -> str:
        """Use the month in the slip, not the folder that it was found in."""
        year, month = map(int, self.month.split("-"))
        start = year - (month < 4)
        folder = f"FY{start}{(start + 1) % 100:02d}"
        return f"{PREFIX}{folder}/{self.path.name}"


def check(path: Path) -> Slip:
    """Read one slip exactly as BookKeeper does."""
    content = path.read_bytes()
    source = StatementInput("salary.pdf", content)
    reader = SalarySlipReader()
    try:
        with PdfDocumentReader().open(source) as document:
            context = StatementContext(source, document)
            if not any(p.extract_text() for p in document.pdf.pages):
                return Slip(path, b"", None, "no_text")
            if not reader.can_read(context):
                return Slip(path, b"", None, "unknown_layout")
            result = reader.read(context)
    except StatementValidationError as error:
        return Slip(path, b"", None, str(error).replace(" ", "_").lower())
    except Exception:
        return Slip(path, b"", None, "unreadable_pdf")
    return Slip(path, content, result.metadata["statement_period"][0][:7])


def collect(folder: Path) -> list[Slip]:
    """Check every slip below a folder. Files that share a key are refused."""
    slips = [
        check(path)
        for path in sorted(folder.rglob("*"))
        if path.suffix.lower() == ".pdf" and "payslip" in path.name.lower()
    ]
    keys = Counter(slip.key for slip in slips if slip.reason is None)
    return [
        (
            Slip(slip.path, b"", slip.month, "repeated_name")
            if slip.reason is None and keys[slip.key] > 1
            else slip
        )
        for slip in slips
    ]


def upload(client, bucket: str, slip: Slip) -> str:
    """Store one slip, and never replace a stored one."""
    from botocore.exceptions import ClientError

    try:
        client.put_object(
            Bucket=bucket,
            Key=slip.key,
            Body=slip.content,
            ContentType="application/pdf",
            IfNoneMatch="*",
        )
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code == "PreconditionFailed":
            return "already_stored"
        raise SystemExit(f"Upload stopped: {code}") from None
    return "uploaded"


def _s3_client():
    import boto3

    return boto3.client("s3")


def main(
    arguments: list[str] | None = None,
    *,
    client_factory: Callable[[], object] = _s3_client,
) -> int:
    parser = argparse.ArgumentParser(description="Upload salary slips to S3.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--bucket")
    parser.add_argument(
        "--apply", action="store_true", help="upload the files"
    )
    options = parser.parse_args(arguments)
    if not options.folder.is_dir():
        parser.error("the folder does not exist")
    if options.apply and not options.bucket:
        parser.error("--apply needs --bucket")

    slips = collect(options.folder)
    ready = [slip for slip in slips if slip.reason is None]
    refused = [slip for slip in slips if slip.reason is not None]
    outcomes = Counter()
    client = client_factory() if options.apply and ready else None
    for slip in sorted(ready, key=lambda item: item.month):
        outcome = (
            upload(client, options.bucket, slip) if client else "would_upload"
        )
        outcomes[outcome] += 1
        print(slip.key.split("/")[-2], slip.month, outcome)
    for slip in refused:
        outcomes["refused"] += 1
        print("refused", slip.reason, slip.path.name)
    print(", ".join(f"{k}: {n}" for k, n in outcomes.items()) or "no slips")
    return 1 if refused or not slips else 0


if __name__ == "__main__":
    sys.exit(main())
