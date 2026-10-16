"""Composite password provider that chains multiple providers.

The class enables local config, KMS, and Secrets Manager providers to be
combined without changing statement reader logic.
"""

from __future__ import annotations

from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_provider import (
    PasswordProvider,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class CompositePasswordProvider:
    """Aggregates ordered password candidates from multiple providers."""

    def __init__(self, providers: list[PasswordProvider]) -> None:
        """Create the composite from ordered providers."""

        self._providers = providers

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Return unique candidates from all configured providers."""

        candidates: list[PasswordCandidate] = []
        seen_secrets: set[str] = set()

        for provider in self._providers:
            for candidate in provider.get_password_candidates(request):
                if candidate.secret in seen_secrets:
                    continue

                seen_secrets.add(candidate.secret)
                candidates.append(candidate)

        return candidates
