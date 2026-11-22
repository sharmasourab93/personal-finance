"""Standalone Gmail credentials and OAuth client creation.

This module accepts credential values or a caller-supplied loader. It never
resolves AWS references, reads application repositories, or persists tokens.
Environment authentication expects actual OAuth values; callers using a secret
backend must resolve their references outside the Gmail package first.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from email_reader.models import EmailReaderError

GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly",)
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


class AuthenticationError(EmailReaderError):
    """A fixed failure code without credential values or provider diagnostics."""


class GmailClientProvider(Protocol):
    """The sole authentication capability needed by the Gmail reader."""

    def get_client(self, connection_id: str) -> Any: ...


@dataclass(frozen=True)
class GmailCredentials:
    """OAuth values whose implicit representation never reveals their contents."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)

    def __post_init__(self) -> None:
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
        if "installed" in credentials and "web" in credentials:
            raise AuthenticationError("invalid_credentials_configuration")
        if "installed" in credentials:
            client = credentials["installed"]
        elif "web" in credentials:
            client = credentials["web"]
        else:
            client = credentials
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

        Choose GMAIL_CREDENTIALS_JSON or all three GMAIL_CLIENT_ID,
        GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN variables. Mixing these forms
        or supplying only some individual values is an error. A
        GMAIL_CREDENTIALS_REFERENCE alone requires external resolution: Gmail
        authentication does not interpret a parameter name as a secret value.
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
        """Explicitly export secret values; callers must not log this mapping."""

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


def _allow_non_oauth_record(record: logging.LogRecord) -> bool:
    """Keep shared handlers useful for records outside the protected SDKs."""
    return not any(
        record.name == namespace or record.name.startswith(namespace + ".")
        for namespace in _OAUTH_LOG_NAMESPACES
    )


def silence_oauth_logs() -> None:
    """Suppress sensitive SDK diagnostics without changing host HTTP loggers.

    OAuth/Google SDK boundaries stop callback URLs and token responses from
    propagating. Existing handlers remain installed; a selective filter also
    protects handlers reached by newly created SDK descendants. Shared handlers
    continue to accept unrelated application records. Generic requests/urllib3
    logger configuration is left untouched. Application failures use fixed codes.
    """

    names = set(_OAUTH_LOG_NAMESPACES)
    for name in tuple(logging.Logger.manager.loggerDict):
        if any(
            name.startswith(namespace + ".") for namespace in _OAUTH_LOG_NAMESPACES
        ):
            names.add(name)
    for name in names:
        logger = logging.getLogger(name)
        logger.disabled = True
        # A disabled ancestor can still handle records propagated by a new child.
        # Filter its existing handlers instead of removing application handlers.
        for handler in tuple(logger.handlers):
            handler.addFilter(_allow_non_oauth_record)
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        logger.propagate = False


class GmailAuthenticator:
    """Create Gmail clients through an independent credential-loader function.

    Each instance owns its own client cache. Constructors never invoke loaders or
    contact Google. The optional factory receives a GmailCredentials value, which
    allows a caller to supply an API client without importing Google's SDK.
    """

    def __init__(
        self,
        credentials_loader: Callable[[str], GmailCredentials],
        *,
        client_factory: Callable[[GmailCredentials], Any] | None = None,
    ) -> None:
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
        """Load this account's credentials and lazily cache its Gmail client."""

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
        """Bind explicitly supplied credentials to exactly one connection ID."""

        bound_id = _connection_id(connection_id)
        selected = (
            credentials
            if isinstance(credentials, GmailCredentials)
            else GmailCredentials.from_mapping(credentials)
        )

        def load(requested_id: str) -> GmailCredentials:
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
        """Bind environment credentials to GMAIL_CONNECTION_ID, defaulting to default."""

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
        try:
            from google.auth.exceptions import RefreshError, TransportError
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError:
            raise AuthenticationError(
                "gmail_dependencies_unavailable"
            ) from None
        try:
            oauth_credentials = Credentials(
                token=None,
                refresh_token=credentials.refresh_token,
                token_uri=GOOGLE_TOKEN_URI,
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                scopes=GMAIL_SCOPES,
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
            raise AuthenticationError(
                "gmail_client_initialization_failed"
            ) from None


def _refresh_failure_code(error: Exception) -> str:
    """Classify Google's response using fixed codes, never provider messages."""
    allowed = {
        "invalid_grant": "oauth_invalid_grant",
        "invalid_client": "oauth_invalid_client",
        "unauthorized_client": "oauth_unauthorized_client",
        "invalid_scope": "oauth_invalid_scope",
        "invalid_request": "oauth_invalid_request",
        "access_denied": "oauth_access_denied",
        "temporarily_unavailable": "oauth_service_unavailable",
        "server_error": "oauth_service_unavailable",
    }
    # google-auth retains the parsed error response as a separate exception arg.
    # Do not serialize that response, descriptions, or the exception's message.
    for value in error.args:
        if isinstance(value, Mapping):
            code = value.get("error")
            if isinstance(code, str) and code in allowed:
                return allowed[code]
    if getattr(error, "retryable", False):
        return "oauth_service_unavailable"
    return "oauth_refresh_failed"


def _environment(environment: Mapping[str, str] | None) -> Mapping[str, str]:
    if environment is None:
        return os.environ
    if not isinstance(environment, Mapping):
        raise AuthenticationError("invalid_credentials_environment")
    return environment


def _connection_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthenticationError("invalid_connection")
    return value
