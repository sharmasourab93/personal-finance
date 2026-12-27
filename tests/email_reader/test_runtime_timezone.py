"""Check the timezone that the Lambda template gives the runtime."""

import os
import re
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = """
from email_reader.email_discovery import _received_times
print(_received_times(1798743600000)[1])
"""


def test_template_timezone_files_receipts_under_the_indian_month():
    template = _ROOT / "infra" / "cfn" / "email-reader-lambda.yml"
    values = re.findall(
        r'^\s+TZ: "([^"]+)"$', template.read_text("utf-8"), re.MULTILINE
    )
    assert len(values) == 1

    # A new process reads TZ at startup, as the Lambda runtime does.
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        env=os.environ
        | {"TZ": values[0], "PYTHONPATH": str(_ROOT / "personal_finance")},
        capture_output=True,
        text=True,
        check=True,
    )

    # The receipt is 2026-12-31 19:00 UTC.
    assert result.stdout.strip() == "2027-01-01T00:30:00.000+05:30"
