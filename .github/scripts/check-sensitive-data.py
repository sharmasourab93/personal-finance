"""Fail if the Git index holds private files or values that look sensitive.

The pre-commit hook and the test workflow both run this. It reads staged
content, not the working tree, so it checks exactly what would be committed.
Matched values are never printed, because workflow logs may be public.

Pattern checks cannot recognise names, balances or transaction text. Those
still need a person to review the change.
"""

import re
import subprocess
import sys

ALLOWLIST = ".github/sensitive-data-allowlist.txt"

# Kept in step with .gitignore, which "git add --force" can bypass.
PRIVATE_PATH = re.compile(
    r"""
    (?:^|/)financial_data/
    | (?:^|/)(?:config\.json|email_labels\.seed\.json|client_secret[^/]*)$
    | (?:^|/)\.env(?!\.example$)[^/]*$
    | \.(?:pdf|xlsx?|xlsm|csv|tsv|eml|mbox|msg|pem|key|p12|pfx|dump|sqlite3?)$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_START = r"(?<![0-9A-Za-z])"
_END = r"(?![0-9A-Za-z])"
RULES = {
    # Credentials
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "aws-access-key": rf"{_START}(?:AKIA|ASIA)[A-Z0-9]{{16}}{_END}",
    "google-credential": (
        r"GOCSPX-[\w-]{10}|AIza[\w-]{30}|ya29\.[\w-]{10}|1//0[\w-]{20}"
    ),
    "github-token": r"gh[pousr]_[A-Za-z0-9]{30}|github_pat_\w{30}",
    # AWS resources
    "aws-resource-id": (
        rf"{_START}(?:ami|eni|i|igw|nat|rtb|sg|subnet|vol|vpc|vpce)"
        rf"-(?:[0-9a-f]{{17}}|[0-9a-f]{{8}}){_END}"
    ),
    "aws-endpoint": r"[\w-]+\.[\w-]+\.[\w-]+\.rds\.amazonaws\.com",
    # Account, card, demat and reference numbers, and AWS account IDs. The
    # lookbehind skips the decimal places of a number.
    "long-number": r"(?<![0-9A-Za-z.])\d{11,18}(?![0-9A-Za-z])",
    "card-number": (
        r"(?<![0-9A-Za-z])\d{4}([ -])\d{4}\1\d{4}\1\d{4}(?![0-9A-Za-z])"
    ),
    # Personal identifiers
    "phone-number": r"(?<![0-9A-Za-z.])[6-9]\d{9}(?![0-9A-Za-z])",
    "pan": rf"{_START}[A-Z]{{3}}[ABCFGHJLPT][A-Z]\d{{4}}[A-Z]{_END}",
    "ifsc": rf"{_START}[A-Z]{{4}}0[A-Z0-9]{{6}}{_END}",
    "upi-id": r"[\w.-]+@(?:ok[a-z]+|ybl|ibl|axl|apl|upi|paytm)\b(?!\.\w)",
    "email-address": r"[\w.+-]+@(?:[\w-]+\.)+[A-Za-z]{2,}",
}
RULES = {name: re.compile(pattern) for name, pattern in RULES.items()}

# Domains reserved for examples, and the address used in commit trailers.
SAFE_EMAIL = re.compile(
    r"@(?:[\w-]+\.)*(?:example\.(?:com|net|org)|example|invalid|test)$"
    r"|^noreply@",
    re.IGNORECASE,
)


def staged_files():
    """Return the staged content of every tracked file."""
    listing = subprocess.check_output(["git", "ls-files", "--stage", "-z"])
    files = {}
    for record in listing.split(b"\0"):
        if not record:
            continue
        details, path = record.split(b"\t", 1)
        mode, blob, _ = details.split()
        if mode != b"160000":  # A submodule has no content here.
            files[path.decode("utf-8", "replace")] = blob
    output = subprocess.run(
        ["git", "cat-file", "--batch"],
        input=b"".join(blob + b"\n" for blob in files.values()),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    position = 0
    for path in files:
        end = output.index(b"\n", position)
        size = int(output[position:end].split()[2])
        files[path] = output[end + 1 : end + 1 + size]
        position = end + size + 2
    return files


def allowed_values(files):
    lines = files.get(ALLOWLIST, b"").decode("utf-8").splitlines()
    return {
        line.strip()
        for line in lines
        if line.strip() and not line.startswith("#")
    }


def matches(text, allowed):
    """Yield the name of each rule that finds a value not on the list."""
    for name, rule in RULES.items():
        for match in rule.finditer(text):
            value = match[0]
            if value in allowed:
                continue
            if name == "email-address" and SAFE_EMAIL.search(value):
                continue
            yield name


def check(files):
    """Yield the path, line and rule of each problem. Line 0 is the path."""
    allowed = allowed_values(files)
    for path, content in files.items():
        if PRIVATE_PATH.search(path):
            yield path, 0, "private-file"
        for name in matches(path, allowed):
            yield path, 0, name
        if b"\0" in content:
            # UTF-16 and binary files would otherwise pass unread.
            if path not in allowed:
                yield path, 0, "unreadable-file"
            continue
        text = content.decode("utf-8", "replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for name in matches(line, allowed):
                yield path, number, name


def main():
    problems = sorted(set(check(staged_files())))
    for path, number, name in problems:
        # Statement filenames can contain account numbers and addresses.
        shown = re.sub(r"\d{5,}", "<digits>", path)
        shown = re.sub(r"[^/]*@[^/]*", "<hidden>", shown)
        print(f"{shown}:{number}: {name}" if number else f"{shown}: {name}")
    if not problems:
        print("No sensitive data patterns found.")
        return 0
    print(
        f"\n{len(problems)} possible problem(s). Values are not shown.\n"
        "Remove real data. If a credential was ever pushed, replace it.\n"
        f"Add a value to {ALLOWLIST} only if it is invented."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
