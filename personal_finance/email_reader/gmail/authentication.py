"""Standalone Gmail credentials and OAuth client creation.

Supply resolved credential values or a credential loader. Application code
owns secret resolution and token persistence.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol

from email_reader.core.errors import AuthenticationError, EmailReaderError

_LOGGER = logging.getLogger(__name__)

GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
OAUTH_CLIENT_TYPES = ("installed", "web")

_REFRESH_FAILURE_CODES = {
    "invalid_grant": "oauth_invalid_grant",
    "invalid_client": "oauth_invalid_client",
    "unauthorized_client": "oauth_unauthorized_client",
    "invalid_scope": "oauth_invalid_scope",
    "invalid_request": "oauth_invalid_request",
    "access_denied": "oauth_access_denied",
    "temporarily_unavailable": "oauth_service_unavailable",
    "server_error": "oauth_service_unavailable",
}


class GmailClientProvider(Protocol):
    """The sole authentication capability needed by the Gmail reader."""

    def get_client(self, connection_id: str) -> Any:
        """Return the Gmail client bound to a connection."""
        ...


@dataclass(frozen=True)
class GmailCredentials:
    """Hold OAuth credentials with a redacted representation."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)

    def __post_init__(self) -> None:
        """Require all credential values before building a client."""
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.client_id,
                self.client_secret,
                self.refresh_token,
            )
        ):
            raise AuthenticationError(
                "missing_oauth_credentials_or_refresh_token"
            )

    @classmethod
    def from_mapping(cls, credentials: Mapping[str, Any]) -> GmailCredentials:
        """Accept flat OAuth JSON or installed/web JSON plus a refresh token.

        An OAuth client download alone has no account refresh token. For nested
        downloads the refresh_token belongs alongside the installed/web object.
        Additional authorized-user JSON fields are harmless and are ignored.
        """

        if not isinstance(credentials, Mapping):
            raise AuthenticationError("invalid_credentials_configuration")
        # An authorized-user payload is flat. Client downloads wrap the ID
        # and secret under one client type and keep the refresh token outside.
        client_types = [
            kind for kind in OAUTH_CLIENT_TYPES if kind in credentials
        ]
        if len(client_types) > 1:
            raise AuthenticationError("invalid_credentials_configuration")
        client = credentials[client_types[0]] if client_types else credentials
        if not isinstance(client, Mapping):
            raise AuthenticationError("invalid_credentials_configuration")
        return cls(
            client_id=client.get("client_id"),
            client_secret=client.get("client_secret"),
            refresh_token=credentials.get("refresh_token"),
        )

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> GmailCredentials:
        """Read one complete credential source from an explicitly supplied env.

        Choose GMAIL_CREDENTIALS_JSON or all three of GMAIL_CLIENT_ID,
        GMAIL_CLIENT_SECRET, and GMAIL_REFRESH_TOKEN. Resolve
        GMAIL_CREDENTIALS_REFERENCE in the application before using it.
        """

        selected = _environment(environment)
        names = (
            "GMAIL_CLIENT_ID",
            "GMAIL_CLIENT_SECRET",
            "GMAIL_REFRESH_TOKEN",
        )
        has_json = "GMAIL_CREDENTIALS_JSON" in selected
        has_individual = any(name in selected for name in names)
        if has_json and has_individual:
            raise AuthenticationError("mixed_credentials_environment")
        if has_json:
            try:
                payload = json.loads(selected["GMAIL_CREDENTIALS_JSON"])
            except TypeError, ValueError:
                raise AuthenticationError(
                    "invalid_credentials_environment"
                ) from None
            return cls.from_mapping(payload)
        if has_individual:
            if not all(
                isinstance(selected.get(name), str) and selected[name].strip()
                for name in names
            ):
                raise AuthenticationError("incomplete_credentials_environment")
            return cls(
                client_id=selected["GMAIL_CLIENT_ID"],
                client_secret=selected["GMAIL_CLIENT_SECRET"],
                refresh_token=selected["GMAIL_REFRESH_TOKEN"],
            )
        if selected.get("GMAIL_CREDENTIALS_REFERENCE"):
            raise AuthenticationError("env_requires_external_resolution")
        raise AuthenticationError("credentials_not_configured")

    def to_mapping(self) -> dict[str, str]:
        """Export secret values for a caller-owned credential store."""

        return {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
        }


_OAUTH_LOG_NAMESPACES = (
    "google_auth_oauthlib",
    "google.auth",
    "googleapiclient",
    "google_auth_httplib2",
    "httplib2",
    "oauthlib",
    "requests_oauthlib",
)
_OAUTH_LOG_PREFIXES = tuple(name + "." for name in _OAUTH_LOG_NAMESPACES)


def _is_oauth_logger(name: str) -> bool:
    """Recognize a protected SDK namespace or one of its descendants."""
    return name in _OAUTH_LOG_NAMESPACES or name.startswith(
        _OAUTH_LOG_PREFIXES
    )


def _allow_non_oauth_record(record: logging.LogRecord) -> bool:
    """Keep shared handlers useful for records outside the protected SDKs."""
    return not _is_oauth_logger(record.name)


def silence_oauth_logs() -> None:
    """Suppress diagnostics that can expose callbacks or token responses.

    Filter shared handlers so they still accept unrelated application records
    when these SDKs create new descendant loggers.
    """

    names = set(_OAUTH_LOG_NAMESPACES)
    names.update(
        name
        for name in tuple(logging.Logger.manager.loggerDict)
        if _is_oauth_logger(name)
    )
    for name in names:
        logger = logging.getLogger(name)
        logger.disabled = True
        # New descendants can still reach this logger's handlers.
        for handler in tuple(logger.handlers):
            handler.addFilter(_allow_non_oauth_record)
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        logger.propagate = False


class GmailAuthenticator:
    """Create and cache Gmail clients through an injected credential loader.

    A caller can inject a factory that accepts validated GmailCredentials.
    Credentials and SDK clients are loaded lazily for each connection.
    """

    def __init__(
        self,
        credentials_loader: Callable[[str], GmailCredentials],
        *,
        client_factory: Callable[[GmailCredentials], Any] | None = None,
    ) -> None:
        """Bind the loader and an optional factory for Gmail clients."""
        if not callable(credentials_loader) or (
            client_factory is not None and not callable(client_factory)
        ):
            raise AuthenticationError("invalid_authentication_configuration")
        self._credentials_loader = credentials_loader
        self._client_factory = (
            client_factory
            if client_factory is not None
            else self._create_client
        )
        self._clients: dict[str, Any] = {}
        silence_oauth_logs()

    def get_client(self, connection_id: str) -> Any:
        """Load and cache the Gmail client for one connection."""

        _connection_id(connection_id)
        if connection_id in self._clients:
            return self._clients[connection_id]
        try:
            credentials = self._credentials_loader(connection_id)
        except EmailReaderError:
            raise
        except Exception:
            raise AuthenticationError("credentials_loader_failed") from None
        if not isinstance(credentials, GmailCredentials):
            raise AuthenticationError("invalid_credentials_configuration")

        # Cache the client only after the factory returns a usable result.
        try:
            client = self._client_factory(credentials)
            if client is None:
                raise AuthenticationError("gmail_client_initialization_failed")
        except EmailReaderError:
            raise
        except Exception:
            raise AuthenticationError(
                "gmail_client_initialization_failed"
            ) from None
        self._clients[connection_id] = client
        return client

    @classmethod
    def from_credentials(
        cls,
        credentials: GmailCredentials | Mapping[str, Any],
        *,
        connection_id: str = "default",
        client_factory: Callable[[GmailCredentials], Any] | None = None,
    ) -> GmailAuthenticator:
        """Bind supplied credentials to one connection."""

        bound_id = _connection_id(connection_id)
        selected = (
            credentials
            if isinstance(credentials, GmailCredentials)
            else GmailCredentials.from_mapping(credentials)
        )

        def load(requested_id: str) -> GmailCredentials:
            """Return the credentials only for their bound connection."""
            if requested_id != bound_id:
                raise AuthenticationError("invalid_connection")
            return selected

        return cls(load, client_factory=client_factory)

    @classmethod
    def from_environment(
        cls,
        environment: Mapping[str, str] | None = None,
        *,
        connection_id: str | None = None,
        client_factory: Callable[[GmailCredentials], Any] | None = None,
    ) -> GmailAuthenticator:
        """Bind environment credentials to the configured connection ID."""

        selected = _environment(environment)
        bound_id = (
            connection_id
            if connection_id is not None
            else selected.get("GMAIL_CONNECTION_ID", "default")
        )
        return cls.from_credentials(
            GmailCredentials.from_environment(selected),
            connection_id=bound_id,
            client_factory=client_factory,
        )

    @staticmethod
    def _create_client(credentials: GmailCredentials) -> Any:
        """Refresh credentials and build the Gmail SDK client."""
        try:
            from google.auth.exceptions import RefreshError, TransportError
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError:
            _LOGGER.error(
                "Gmail client initialization failed "
                "[reason=gmail_dependencies_unavailable]"
            )
            raise AuthenticationError(
                "gmail_dependencies_unavailable"
            ) from None

        # Classify token refresh errors before constructing the API client.
        try:
            oauth_credentials = Credentials(
                token=None,
                refresh_token=credentials.refresh_token,
                token_uri=GOOGLE_TOKEN_URI,
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                scopes=GMAIL_SCOPES,
            )
            # The same credential instance handles refreshes during reads.
            oauth_credentials.refresh = partial(
                _refresh_with_logging, oauth_credentials.refresh
            )
            oauth_credentials.refresh(Request())
        except RefreshError as error:
            raise AuthenticationError(_refresh_failure_code(error)) from None
        except TransportError:
            raise AuthenticationError("oauth_transport_failed") from None
        except Exception:
            raise AuthenticationError("oauth_refresh_failed") from None
        try:
            # The authorized transport refreshes expired access tokens during
            # subsequent API calls. The refresh token never enters diagnostics.
            return build(
                "gmail",
                "v1",
                credentials=oauth_credentials,
                cache_discovery=False,
            )
        except Exception:
            _LOGGER.error(
                "Gmail client initialization failed "
                "[reason=gmail_client_initialization_failed]"
            )
            raise AuthenticationError(
                "gmail_client_initialization_failed"
            ) from None


def _refresh_with_logging(refresh: Callable[[Any], Any], request: Any) -> Any:
    """Log direct and transport-driven refreshes while preserving SDK errors."""
    from google.auth.exceptions import RefreshError, TransportError

    _LOGGER.debug("Gmail token refresh started")
    try:
        result = refresh(request)
    except Exception as error:
        if isinstance(error, RefreshError):
            reason = _refresh_failure_code(error)
        elif isinstance(error, TransportError):
            reason = "oauth_transport_failed"
        else:
            reason = "oauth_refresh_failed"
        _LOGGER.warning("Gmail token refresh failed [reason=%s]", reason)
        raise
    _LOGGER.info("Gmail token refresh completed")
    return result


def _refresh_failure_code(error: Exception) -> str:
    """Map Google's refresh error to a fixed reason code."""
    # google-auth carries the parsed response separately from its message.
    for value in error.args:
        if isinstance(value, Mapping):
            code = value.get("error")
            if isinstance(code, str) and code in _REFRESH_FAILURE_CODES:
                return _REFRESH_FAILURE_CODES[code]
    if getattr(error, "retryable", False):
        return "oauth_service_unavailable"
    return "oauth_refresh_failed"


def _environment(environment: Mapping[str, str] | None) -> Mapping[str, str]:
    """Use the provided environment or the current process environment."""
    if environment is None:
        return os.environ
    if not isinstance(environment, Mapping):
        raise AuthenticationError("invalid_credentials_environment")
    return environment


def _connection_id(value: str) -> str:
    """Validate the connection ID while preserving its exact value."""
    if not isinstance(value, str) or not value.strip():
        raise AuthenticationError("invalid_connection")
    return value
