"""Password candidates from an already-loaded alias-to-password dictionary."""

from __future__ import annotations

import re
from collections.abc import Mapping

from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class MappingPasswordProvider:
    """Rank and deduplicate password values independently of their source."""

    def __init__(self, passwords: Mapping[str, str]) -> None:
        """Snapshot an alias dictionary without changing password characters."""

        if not isinstance(passwords, Mapping) or any(
            not isinstance(alias, str) or not isinstance(secret, str)
            for alias, secret in passwords.items()
        ):
            raise DocumentReadError(
                "Password configuration must map strings to strings"
            )
        self._passwords = dict(passwords)

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Prefer source-related aliases while retaining opaque-name fallbacks."""

        source_key = self._normalize(request.source_uri)
        ranked_items = sorted(
            self._passwords.items(),
            key=lambda item: (
                self._normalize(item[0]) not in source_key,
                item[0],
            ),
        )
        candidates: list[PasswordCandidate] = []
        seen_secrets: set[str] = set()
        for provider_key, secret in ranked_items:
            if not secret or secret in seen_secrets:
                continue
            seen_secrets.add(secret)
            candidates.append(
                PasswordCandidate(provider_key=provider_key, secret=secret)
            )
        return candidates

    @staticmethod
    def _normalize(value: str) -> str:
        """Normalize alias and source hints without ever modifying passwords."""

        return re.sub(r"[^a-z0-9]+", "", value.lower())
