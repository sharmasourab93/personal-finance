"""AWS Secrets Manager password provider.

This provider is optional. It imports boto3 lazily so local development can run
without AWS dependencies installed.
"""

from __future__ import annotations

import json
from typing import Any

from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class SecretsManagerPasswordProvider:
    """Reads password candidates from one AWS Secrets Manager secret."""

    def __init__(self, secret_id: str, region_name: str | None = None) -> None:
        """Create the provider for a secret id."""

        self._secret_id = secret_id
        self._region_name = region_name

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Return password candidates from the configured secret."""

        del request
        secret_map = self._load_secret_map()

        candidates: list[PasswordCandidate] = []
        for provider_key, secret in secret_map.items():
            if isinstance(secret, str) and secret:
                candidates.append(
                    PasswordCandidate(provider_key=provider_key, secret=secret)
                )

        return candidates

    def _load_secret_map(self) -> dict[str, Any]:
        """Load and parse the JSON object stored in Secrets Manager."""

        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise DocumentReadError(
                "boto3 is required for SecretsManagerPasswordProvider"
            ) from exc

        client_kwargs = {}
        if self._region_name:
            client_kwargs["region_name"] = self._region_name

        client = boto3.client("secretsmanager", **client_kwargs)
        response = client.get_secret_value(SecretId=self._secret_id)
        secret_string = response.get("SecretString", "{}")

        parsed = json.loads(secret_string)
        if not isinstance(parsed, dict):
            raise DocumentReadError(
                "Secrets Manager payload must be a JSON object"
            )

        return parsed
