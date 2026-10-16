"""AWS KMS encrypted JSON password provider.

The provider expects a local JSON object whose values are base64-encoded KMS
ciphertexts. It decrypts each value at runtime and returns password candidates.
This keeps KMS support pluggable without changing readers or services.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.passwords.password_candidate import (
    PasswordCandidate,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class KmsEncryptedConfigPasswordProvider:
    """Reads KMS-encrypted password candidates from a local JSON config."""

    def __init__(
        self,
        encrypted_config_path: str | Path,
        region_name: str | None = None,
    ) -> None:
        """Create the provider with an encrypted config path."""

        self._encrypted_config_path = Path(encrypted_config_path)
        self._region_name = region_name

    def get_password_candidates(
        self,
        request: PasswordRequest,
    ) -> list[PasswordCandidate]:
        """Return KMS-decrypted password candidates."""

        del request
        encrypted_config = self._load_encrypted_config()
        kms_client = self._kms_client()
        candidates: list[PasswordCandidate] = []

        for provider_key, encrypted_value in encrypted_config.items():
            if not isinstance(encrypted_value, str) or not encrypted_value:
                continue

            ciphertext = base64.b64decode(encrypted_value)
            response = kms_client.decrypt(CiphertextBlob=ciphertext)
            plaintext = response["Plaintext"].decode("utf-8")
            candidates.append(
                PasswordCandidate(provider_key=provider_key, secret=plaintext)
            )

        return candidates

    def _load_encrypted_config(self) -> dict[str, Any]:
        """Load the encrypted JSON config from disk."""

        try:
            raw_text = self._encrypted_config_path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except OSError as exc:
            raise DocumentReadError(
                f"Could not read KMS config: {self._encrypted_config_path}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise DocumentReadError(
                f"KMS config is not valid JSON: {self._encrypted_config_path}"
            ) from exc

        if not isinstance(parsed, dict):
            raise DocumentReadError("KMS config must be a JSON object")

        return parsed

    def _kms_client(self) -> Any:
        """Build a boto3 KMS client lazily."""

        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise DocumentReadError(
                "boto3 is required for KmsEncryptedConfigPasswordProvider"
            ) from exc

        client_kwargs = {}
        if self._region_name:
            client_kwargs["region_name"] = self._region_name

        return boto3.client("kms", **client_kwargs)
