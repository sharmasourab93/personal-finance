"""Independent secret resolution and password selection adapters."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from email_reader.core.contracts import SecretResolver
from email_reader.core.errors import EmailReaderError
from email_reader.core.models import (
    Connection,
    SecretReference,
    StatementSettings,
)

logger = logging.getLogger(__name__)


class SsmParameterSecretResolver:
    """Resolve JSON parameters or hierarchies of individual SSM values.

    A reference supplies an SSM parameter name or hierarchy path directly, or
    points to an environment variable containing that name or path. The
    resolver decrypts values through the injected SSM client.

    Hierarchy entries use relative names as aliases. Their cache lasts for
    one resolver instance, so a new invocation can pick up updated secrets.
    """

    def __init__(self, client: Any, environment: Mapping[str, str]) -> None:
        """Bind the SSM client and the environment for indirect references."""
        self._client = client
        self._environment = environment
        self._paths: dict[str, dict[str, str]] = {}

    def resolve(self, reference: SecretReference | str) -> Mapping[str, Any]:
        """Dispatch a validated reference to its SSM retrieval method."""
        # A plain name is shorthand for a single JSON parameter.
        if isinstance(reference, str):
            reference = {"parameter": reference}
        if not isinstance(reference, Mapping) or len(reference) != 1:
            raise EmailReaderError("invalid_secret_reference")
        kind, name = next(iter(reference.items()))

        # Pair the retrieval method with its environment lookup flag.
        routes = {
            "parameter": (self._resolve_parameter, False),
            "parameter_env": (self._resolve_parameter, True),
            "path": (self._resolve_path, False),
            "path_env": (self._resolve_path, True),
        }
        route = routes.get(kind)
        if route is None or not isinstance(name, str) or not name:
            raise EmailReaderError("invalid_secret_reference")

        retrieve, from_environment = route
        if from_environment:
            name = self._environment.get(name)
            if not isinstance(name, str) or not name:
                raise EmailReaderError("ssm_reference_not_configured")
        logger.debug("Resolving SSM secret [reference_type=%s]", kind)
        return retrieve(name)

    def _resolve_parameter(self, name: str) -> Mapping[str, Any]:
        """Read a decrypted JSON object from a single parameter."""
        # Suppress SDK diagnostics that may contain configuration details.
        try:
            response = self._client.get_parameter(
                Name=name, WithDecryption=True
            )
        except Exception as error:
            logger.warning(
                "SSM get_parameter failed [error_type=%s]",
                type(error).__name__,
            )
            raise EmailReaderError("ssm_parameter_unavailable") from None
        parameter = (
            response.get("Parameter")
            if isinstance(response, Mapping)
            else None
        )
        raw = (
            parameter.get("Value") if isinstance(parameter, Mapping) else None
        )
        if not isinstance(raw, str):
            raise EmailReaderError("invalid_ssm_response")

        try:
            payload = json.loads(raw)
        except ValueError, TypeError:
            raise EmailReaderError("invalid_secret_configuration") from None
        if not isinstance(payload, dict):
            raise EmailReaderError("invalid_secret_configuration")
        return payload

    def _resolve_path(self, path: str) -> Mapping[str, str]:
        """Read and cache all secrets under an SSM hierarchy."""
        path = path.rstrip("/")
        if (
            not path.startswith("/")
            or "//" in path
            or any(part in {".", ".."} for part in path.split("/"))
        ):
            raise EmailReaderError("invalid_ssm_path")
        if path in self._paths:
            return dict(self._paths[path])

        # Advance the cursor only after validating each page and its aliases.
        prefix = path + "/"
        values: dict[str, str] = {}
        token = None
        seen_tokens: set[str] = set()
        while True:
            request: dict[str, Any] = {
                "Path": path,
                "Recursive": True,
                "WithDecryption": True,
                "MaxResults": 10,
            }
            if token is not None:
                request["NextToken"] = token
            try:
                response = self._client.get_parameters_by_path(**request)
            except Exception as error:
                logger.warning(
                    "SSM get_parameters_by_path failed [error_type=%s]",
                    type(error).__name__,
                )
                raise EmailReaderError("ssm_parameters_unavailable") from None
            if not isinstance(response, Mapping):
                raise EmailReaderError("invalid_ssm_response")

            parameters = response.get("Parameters", [])
            if not isinstance(parameters, list):
                raise EmailReaderError("invalid_ssm_response")
            for parameter in parameters:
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

        # Cache only a complete hierarchy and return a copy to the caller.
        if not values:
            raise EmailReaderError("ssm_parameters_unavailable")
        self._paths[path] = values
        return dict(values)


class ReferencedStatementSettingsProvider:
    """Read one label's settings from the connection's secret parameter."""

    def __init__(self, secrets: SecretResolver) -> None:
        """Use the supplied resolver for connection-specific settings."""
        self._secrets = secrets

    def get_settings(
        self, connection: Connection, label: str
    ) -> StatementSettings:
        """Accept pairs, named settings, and legacy password strings."""
        reference = connection.get("password_reference")
        if reference is None:
            return StatementSettings()

        payload = self._secrets.resolve(reference)
        if label not in payload:
            return StatementSettings()

        return self.parse_entry(payload[label])

    @staticmethod
    def parse_entry(entry: Any) -> StatementSettings:
        """Normalize one configured label without additional SSM reads."""
        if isinstance(entry, str):
            return StatementSettings(password=entry or None)
        if isinstance(entry, list):
            if len(entry) != 2:
                raise EmailReaderError("invalid_statement_configuration")
            password, prefix = entry
            # An empty first slot is a passwordless notification route.
            entry = {"s3_prefix": prefix}
            if password != "":
                entry["password"] = password
        if not isinstance(entry, Mapping) or entry.keys() - {
            "password",
            "s3_prefix",
        }:
            raise EmailReaderError("invalid_statement_configuration")

        prefix = entry.get("s3_prefix")
        password = entry.get("password")
        if not isinstance(prefix, str) or not prefix.strip():
            raise EmailReaderError("invalid_statement_configuration")
        if "password" in entry and (
            not isinstance(password, str) or not password
        ):
            raise EmailReaderError("invalid_statement_configuration")
        return StatementSettings(password=password, s3_prefix=prefix)


class ReferencedPasswordProvider(ReferencedStatementSettingsProvider):
    """Expose the password-only interface over the same secret resolver."""

    def get_password(self, connection: Connection, alias: str) -> str:
        """Return the configured password or report its absence."""
        password = self.get_settings(connection, alias).password
        if password is None:
            raise EmailReaderError("pdf_password_unavailable")
        return password
