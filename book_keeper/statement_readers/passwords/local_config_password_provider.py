"""Local JSON password provider for development and local execution.

Algorithm:
1. Load a simple JSON object where keys are statement aliases and values are
   PDF passwords.
2. Rank entries whose normalized key appears in the file path ahead of generic
   fallback entries.
3. Return all unique password candidates so encrypted PDFs can still open when
   the filename lacks a bank hint.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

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


class LocalConfigPasswordProvider:
    """Reads password candidates from a local JSON config file."""

    def __init__(self, config_path: str | Path) -> None:
        """Create the provider with a local config path."""

        self._config_path = Path(config_path)

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Return password candidates without exposing secret values."""

        config = self._load_config()
        # Preserve the local provider's historical treatment of non-password
        # entries while sharing candidate ordering with environment/dict input.
        passwords = {
            key: value
            for key, value in config.items()
            if isinstance(value, str)
        }
        return MappingPasswordProvider(passwords).get_password_candidates(
            request
        )

    def _load_config(self) -> dict[str, Any]:
        """Load and validate the local JSON object."""

        try:
            raw_text = self._config_path.read_text(encoding="utf-8")
            config = json.loads(raw_text)
        except OSError as exc:
            raise DocumentReadError(
                f"Could not read password config: {self._config_path}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise DocumentReadError(
                f"Password config is not valid JSON: {self._config_path}"
            ) from exc

        if not isinstance(config, dict):
            raise DocumentReadError(
                f"Password config must be a JSON object: {self._config_path}"
            )

        return config
