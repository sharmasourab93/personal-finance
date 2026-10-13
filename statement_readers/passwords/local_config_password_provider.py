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
import re
from pathlib import Path
from typing import Any

from statement_readers.exceptions import DocumentReadError
from statement_readers.passwords.password_candidate import PasswordCandidate
from statement_readers.passwords.password_request import PasswordRequest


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
        source_key = self._normalize(request.source_uri)

        # Prefer config keys that look related to the file path, but keep all
        # candidates as a safe fallback for bank PDFs with opaque filenames.
        ranked_items = sorted(
            config.items(),
            key=lambda item: (
                self._normalize(item[0]) not in source_key,
                item[0],
            ),
        )

        candidates: list[PasswordCandidate] = []
        seen_secrets: set[str] = set()

        for provider_key, secret in ranked_items:
            if not isinstance(secret, str) or not secret:
                continue

            # Avoid retrying the same password when multiple aliases share it.
            if secret in seen_secrets:
                continue

            seen_secrets.add(secret)
            candidates.append(
                PasswordCandidate(provider_key=provider_key, secret=secret)
            )

        return candidates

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

    @staticmethod
    def _normalize(value: str) -> str:
        """Normalize text for loose path/key matching."""

        return re.sub(r"[^a-z0-9]+", "", value.lower())
