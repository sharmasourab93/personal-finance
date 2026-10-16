"""Protocol for password provider implementations."""

from __future__ import annotations

from typing import Protocol

from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class PasswordProvider(Protocol):
    """Defines how encrypted PDF password candidates are resolved."""

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Return ordered password candidates for a statement."""
