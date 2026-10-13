"""Model representing one password candidate.

Only the key should be used in diagnostics. The secret value must never be
logged or included in exception messages.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PasswordCandidate:
    """Contains a password candidate and its non-sensitive lookup key."""

    provider_key: str
    secret: str
