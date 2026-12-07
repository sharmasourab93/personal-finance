"""Independent secret resolution and password selection adapters."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from email_reader.core.contracts import SecretResolver
from email_reader.core.errors import EmailReaderError
from email_reader.core.models import Connection, SecretReference, StatementSettings


class SsmParameterSecretResolver:
    """Resolve secrets from SSM using injected client and environment settings.

    A string or parameter/parameter_env reference selects a JSON-object parameter
    (for example Gmail OAuth fields). A path/path_env reference selects individual
    password parameters under a hierarchy. Environment values contain SSM names
    or paths, never secret payloads. Values are retrieved with WithDecryption.

    Hierarchical aliases are relative names including their slash separators:
    /application/passwords/Bank/HDFC/ACStatements becomes Bank/HDFC/ACStatements.
    A per-instance cache avoids refetching a hierarchy for every attachment. The
    default composition creates a new resolver per Lambda invocation so updated
    passwords are retrieved on a subsequent retry.
    """

    def __init__(self, client: Any, environment: Mapping[str, str]) -> None:
        self._client = client
        self._environment = environment
        self._paths: dict[str, dict[str, str]] = {}

    def resolve(self, reference: SecretReference | str) -> Mapping[str, Any]:
        if isinstance(reference, str):
            reference = {"parameter": reference}
        if not isinstance(reference, Mapping) or len(reference) != 1:
            raise EmailReaderError("invalid_secret_reference")
        kind, name = next(iter(reference.items()))
        if kind not in {"parameter", "parameter_env", "path", "path_env"}:
            raise EmailReaderError("invalid_secret_reference")
        if not isinstance(name, str) or not name:
            raise EmailReaderError("invalid_secret_reference")
        if kind.endswith("_env"):
            name = self._environment.get(name)
            if not isinstance(name, str) or not name:
                raise EmailReaderError("ssm_reference_not_configured")
        if kind in {"path", "path_env"}:
            return self._resolve_path(name)
        return self._resolve_parameter(name)

    def _resolve_parameter(self, name: str) -> Mapping[str, Any]:
        try:
            response = self._client.get_parameter(Name=name, WithDecryption=True)
        except Exception:
            raise EmailReaderError("ssm_parameter_unavailable") from None
        parameter = response.get("Parameter") if isinstance(response, Mapping) else None
        raw = parameter.get("Value") if isinstance(parameter, Mapping) else None
        if not isinstance(raw, str):
            raise EmailReaderError("invalid_ssm_response")
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            raise EmailReaderError("invalid_secret_configuration") from None
        if not isinstance(payload, dict):
            raise EmailReaderError("invalid_secret_configuration")
        return payload

    def _resolve_path(self, path: str) -> Mapping[str, str]:
        path = path.rstrip("/")
        if (
            not path.startswith("/")
            or path == ""
            or "//" in path
            or any(part in {".", ".."} for part in path.split("/"))
        ):
            raise EmailReaderError("invalid_ssm_path")
        if path in self._paths:
            return dict(self._paths[path])
        prefix = path + "/"
        values: dict[str, str] = {}
        token = None
        seen_tokens: set[str] = set()
        while True:
            parameters: dict[str, Any] = {
                "Path": path,
                "Recursive": True,
                "WithDecryption": True,
                "MaxResults": 10,
            }
            if token is not None:
                parameters["NextToken"] = token
            try:
                response = self._client.get_parameters_by_path(**parameters)
            except Exception:
                raise EmailReaderError("ssm_parameters_unavailable") from None
            if not isinstance(response, Mapping) or not isinstance(
                response.get("Parameters", []), list
            ):
                raise EmailReaderError("invalid_ssm_response")
            for parameter in response.get("Parameters", []):
                if not isinstance(parameter, Mapping):
                    raise EmailReaderError("invalid_ssm_response")
                name, value = parameter.get("Name"), parameter.get("Value")
                if (
                    not isinstance(name, str)
                    or not name.startswith(prefix)
                    or not isinstance(value, str)
                ):
                    raise EmailReaderError("invalid_ssm_response")
                alias = name.removeprefix(prefix)
                if not alias or alias in values:
                    raise EmailReaderError("invalid_ssm_response")
                values[alias] = value
            # SSM can return an empty page together with a continuation token.
            token = response.get("NextToken")
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen_tokens:
                raise EmailReaderError("invalid_ssm_pagination")
            seen_tokens.add(token)
        if not values:
            raise EmailReaderError("ssm_parameters_unavailable")
        self._paths[path] = values
        return dict(values)


class ReferencedStatementSettingsProvider:
    """Read one label's settings from the connection's statement SecureString."""

    def __init__(self, secrets: SecretResolver) -> None:
        self._secrets = secrets

    def get_settings(self, connection: Connection, label: str) -> StatementSettings:
        """Accept password/prefix pairs, named settings, and legacy passwords."""
        reference = connection.get("password_reference")
        if reference is None:
            return StatementSettings()

        payload = self._secrets.resolve(reference)
        if label not in payload:
            return StatementSettings()
        entry = payload[label]
        if isinstance(entry, str):
            return StatementSettings(password=entry or None)
        if isinstance(entry, list):
            if len(entry) != 2:
                raise EmailReaderError("invalid_statement_configuration")
            password, prefix = entry
            entry = {"password": password, "s3_prefix": prefix}
        if not isinstance(entry, Mapping) or entry.keys() - {"password", "s3_prefix"}:
            raise EmailReaderError("invalid_statement_configuration")

        prefix = entry.get("s3_prefix")
        password = entry.get("password")
        if not isinstance(prefix, str) or not prefix.strip():
            raise EmailReaderError("invalid_statement_configuration")
        if "password" in entry and (not isinstance(password, str) or not password):
            raise EmailReaderError("invalid_statement_configuration")
        return StatementSettings(password=password, s3_prefix=prefix)


class ReferencedPasswordProvider(ReferencedStatementSettingsProvider):
    """Expose the password-only interface for callers that need no S3 settings."""

    def get_password(self, connection: Connection, alias: str) -> str:
        password = self.get_settings(connection, alias).password
        if password is None:
            raise EmailReaderError("pdf_password_unavailable")
        return password
