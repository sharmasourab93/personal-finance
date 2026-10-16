"""Password dictionary supplied as JSON in a Lambda environment variable."""

from __future__ import annotations

import json
import os

from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.passwords.mapping_password_provider import (
    MappingPasswordProvider,
)
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class EnvironmentPasswordProvider:
    """Read password values from STATEMENT_PASSWORDS without file access."""

    def __init__(self, variable_name: str = "STATEMENT_PASSWORDS") -> None:
        """Choose the environment variable containing the alias dictionary."""

        self._variable_name = variable_name

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Decode environment JSON and retain the shared ranking semantics."""

        raw = os.environ.get(self._variable_name)
        if raw is None:
            # Plain PDFs do not require password configuration.
            return []
        try:
            passwords = json.loads(raw)
        except json.JSONDecodeError:
            raise DocumentReadError(
                "Password environment configuration must be valid JSON"
            ) from None
        if not isinstance(passwords, dict):
            raise DocumentReadError(
                "Password environment configuration must be a JSON object"
            )
        return MappingPasswordProvider(passwords).get_password_candidates(
            request
        )
