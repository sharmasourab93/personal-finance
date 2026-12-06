"""Reusable Gmail consent flow with explicit or environment client configuration.

A web application redirects the browser to ``begin_authorization().authorization_url``
and retains the complete AuthorizationRequest in a trusted, short-lived session.
Its callback supplies the full callback URL and that same request to
``complete_authorization``. The host must bind requests to the initiating user,
consume each request once, and persist the returned credentials securely.
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from email_reader.core.errors import AuthenticationError
from email_reader.gmail.authentication import (
    GMAIL_SCOPES,
    GOOGLE_TOKEN_URI,
    GmailCredentials,
    silence_oauth_logs,
)


@dataclass(frozen=True)
class AuthorizationRequest:
    """Sensitive, per-consent session state; never accept it from callback input."""

    authorization_url: str = field(repr=False)
    state: str = field(repr=False)
    code_verifier: str = field(repr=False)
    redirect_uri: str = field(repr=False)
    client_id: str = field(repr=False)


def _validated_client_config(config: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(config, Mapping):
        raise AuthenticationError("invalid_oauth_client_configuration")
    kinds = [name for name in ("web", "installed") if name in config]
    if len(kinds) != 1 or not isinstance(config[kinds[0]], Mapping):
        raise AuthenticationError("invalid_oauth_client_configuration")
    details = dict(config[kinds[0]])
    if not all(
        isinstance(details.get(name), str) and details[name]
        for name in ("client_id", "client_secret", "auth_uri", "token_uri")
    ):
        raise AuthenticationError("invalid_oauth_client_configuration")
    try:
        authorization = urlsplit(details["auth_uri"])
        valid_authorization = (
            authorization.scheme == "https"
            and authorization.netloc == "accounts.google.com"
            and authorization.path in {"/o/oauth2/auth", "/o/oauth2/v2/auth"}
            and not authorization.query
            and not authorization.fragment
        )
    except ValueError:
        valid_authorization = False
    if not valid_authorization or details["token_uri"] != GOOGLE_TOKEN_URI:
        raise AuthenticationError("invalid_google_oauth_endpoints")
    redirect_uris = details.get("redirect_uris")
    if "redirect_uris" in details and (
        not isinstance(redirect_uris, list)
        or any(not isinstance(uri, str) or not uri for uri in redirect_uris)
    ):
        raise AuthenticationError("invalid_oauth_client_configuration")
    return {kinds[0]: details}


def _validated_redirect_uri(redirect_uri: str) -> str:
    if not isinstance(redirect_uri, str) or not redirect_uri:
        raise AuthenticationError("invalid_oauth_redirect_uri")
    try:
        parsed = urlsplit(redirect_uri)
        valid = (
            bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() for character in redirect_uri)
            and (
                parsed.scheme == "https"
                or (
                    parsed.scheme == "http"
                    and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
        )
        # Accessing port also rejects nonnumeric/out-of-range authorities.
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise AuthenticationError("invalid_oauth_redirect_uri")
    return redirect_uri


def create_local_flow(client_config: Mapping[str, Any]) -> Any:
    """Build a Desktop flow for a caller-owned loopback consent runner.

    The caller runs ``run_local_server`` and owns credential persistence. This
    function reads no files, opens no browser, and creates no listening socket.
    """

    config = _validated_client_config(client_config)
    if "installed" not in config:
        raise AuthenticationError("desktop_oauth_client_required")
    silence_oauth_logs()
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow

        return InstalledAppFlow.from_client_config(
            config,
            scopes=GMAIL_SCOPES,
            autogenerate_code_verifier=True,
        )
    except ImportError:
        raise AuthenticationError("oauth_dependency_unavailable") from None
    except Exception:
        raise AuthenticationError("oauth_flow_initialization_failed") from None


class GmailOAuth:
    """Coordinate a browser consent start and callback without persisting tokens.

    A callable ``flow_factory`` may replace Flow.from_client_config; it receives
    the client mapping and the same keyword arguments as Google's factory.
    """

    def __init__(
        self,
        client_config: Mapping[str, Any],
        redirect_uri: str,
        *,
        flow_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._config = _validated_client_config(client_config)
        self._redirect_uri = _validated_redirect_uri(redirect_uri)
        self._client = next(iter(self._config.values()))
        if "web" in self._config:
            # A web client must explicitly register this exact callback. Desktop
            # clients permit caller-chosen loopback ports instead.
            if redirect_uri not in self._client.get("redirect_uris", []):
                raise AuthenticationError("oauth_redirect_uri_not_registered")
        elif urlsplit(redirect_uri).hostname not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise AuthenticationError("desktop_oauth_loopback_required")
        self._flow_factory = flow_factory

    @classmethod
    def from_environment(
        cls,
        environment: Mapping[str, str] | None = None,
        *,
        redirect_uri: str | None = None,
        flow_factory: Callable[..., Any] | None = None,
    ) -> GmailOAuth:
        """Build consent from client values, without an existing refresh token.

        Supply GMAIL_OAUTH_CLIENT_JSON containing a downloaded installed/web
        client, or both GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET. The callback is
        the explicit override or GMAIL_REDIRECT_URI. Individual values describe
        a Web application client: its exact callback must also be registered in
        Google Cloud; constructing this configuration does not register it.

        A reference-only configuration requires external resolution. This module
        never interprets AWS parameter names or performs secret-backend access.
        """

        selected = os.environ if environment is None else environment
        if not isinstance(selected, Mapping):
            raise AuthenticationError("invalid_oauth_environment")
        names = ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET")
        has_json = "GMAIL_OAUTH_CLIENT_JSON" in selected
        has_individual = any(name in selected for name in names)
        if has_json and has_individual:
            raise AuthenticationError("mixed_oauth_client_environment")
        if not has_json and not has_individual:
            if selected.get("GMAIL_CREDENTIALS_REFERENCE"):
                raise AuthenticationError("env_requires_external_resolution")
            raise AuthenticationError("oauth_client_not_configured")
        callback = (
            redirect_uri
            if redirect_uri is not None
            else selected.get("GMAIL_REDIRECT_URI")
        )
        if not isinstance(callback, str) or not callback:
            raise AuthenticationError("oauth_redirect_uri_not_configured")
        if has_json:
            try:
                config = json.loads(selected["GMAIL_OAUTH_CLIENT_JSON"])
            except ValueError, TypeError:
                raise AuthenticationError(
                    "invalid_oauth_client_environment"
                ) from None
        else:
            if not all(
                isinstance(selected.get(name), str) and selected[name].strip()
                for name in names
            ):
                raise AuthenticationError(
                    "incomplete_oauth_client_environment"
                )
            config = {
                "web": {
                    "client_id": selected["GMAIL_CLIENT_ID"],
                    "client_secret": selected["GMAIL_CLIENT_SECRET"],
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": GOOGLE_TOKEN_URI,
                    "redirect_uris": [callback],
                }
            }
        return cls(config, callback, flow_factory=flow_factory)

    def _flow(self, **kwargs: Any) -> Any:
        silence_oauth_logs()
        try:
            factory = self._flow_factory
            if factory is None:
                from google_auth_oauthlib.flow import Flow

                factory = Flow.from_client_config
            return factory(
                self._config,
                scopes=GMAIL_SCOPES,
                redirect_uri=self._redirect_uri,
                **kwargs,
            )
        except ImportError:
            raise AuthenticationError("oauth_dependency_unavailable") from None
        except Exception:
            raise AuthenticationError(
                "oauth_flow_initialization_failed"
            ) from None

    def begin_authorization(self) -> AuthorizationRequest:
        """Request read-only, offline Gmail consent with state and PKCE."""

        flow = self._flow(autogenerate_code_verifier=True)
        try:
            authorization_url, state = flow.authorization_url(
                access_type="offline", prompt="consent"
            )
            verifier = flow.code_verifier
            if (
                not isinstance(authorization_url, str)
                or not authorization_url.startswith(
                    "https://accounts.google.com/"
                )
                or not isinstance(state, str)
                or not state
                or not isinstance(verifier, str)
                or not 43 <= len(verifier) <= 128
                or any(
                    character
                    not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
                    for character in verifier
                )
            ):
                raise AuthenticationError(
                    "invalid_oauth_authorization_request"
                )
            return AuthorizationRequest(
                authorization_url=authorization_url,
                state=state,
                code_verifier=verifier,
                redirect_uri=self._redirect_uri,
                client_id=self._client["client_id"],
            )
        except AuthenticationError:
            raise
        except Exception:
            raise AuthenticationError(
                "oauth_authorization_start_failed"
            ) from None

    def _validated_callback(
        self, authorization_response: str, request: AuthorizationRequest
    ) -> str:
        if (
            not isinstance(request, AuthorizationRequest)
            or request.redirect_uri != self._redirect_uri
            or request.client_id != self._client["client_id"]
            or not isinstance(request.state, str)
            or not request.state
            or not isinstance(request.code_verifier, str)
            or not request.code_verifier
        ):
            raise AuthenticationError("invalid_oauth_session")
        if not isinstance(authorization_response, str):
            raise AuthenticationError("invalid_oauth_callback")
        try:
            parsed = urlsplit(authorization_response)
            callback_uri = urlunsplit(
                (parsed.scheme, parsed.netloc, parsed.path, "", "")
            )
            if callback_uri != self._redirect_uri or parsed.fragment:
                raise AuthenticationError("oauth_callback_redirect_mismatch")
            query = parse_qs(
                parsed.query, keep_blank_values=True, strict_parsing=True
            )
            states = query.get("state", [])
            if (
                len(states) != 1
                or not states[0]
                or not secrets.compare_digest(
                    states[0].encode("utf-8"), request.state.encode("utf-8")
                )
            ):
                raise AuthenticationError("oauth_state_mismatch")
            if "error" in query:
                raise AuthenticationError("oauth_consent_denied")
            codes = query.get("code", [])
            if len(codes) != 1 or not codes[0]:
                raise AuthenticationError("oauth_authorization_code_missing")
        except AuthenticationError:
            raise
        except Exception:
            raise AuthenticationError("invalid_oauth_callback") from None
        # OAuthlib demands HTTPS even for a registered loopback callback. Google
        # InstalledAppFlow applies the same substitution. Exact redirect matching
        # above confines it to the explicitly configured loopback endpoint; the
        # actual redirect_uri sent to the token endpoint remains unchanged.
        if parsed.scheme == "http":
            return urlunsplit(
                ("https", parsed.netloc, parsed.path, parsed.query, "")
            )
        return authorization_response

    def complete_authorization(
        self, authorization_response: str, request: AuthorizationRequest
    ) -> GmailCredentials:
        """Exchange a validated callback for reusable refresh-token credentials."""

        response = self._validated_callback(authorization_response, request)
        flow = self._flow(
            state=request.state,
            code_verifier=request.code_verifier,
            autogenerate_code_verifier=False,
        )
        try:
            flow.fetch_token(authorization_response=response, timeout=30)
            credentials = flow.credentials
            refresh_token = credentials.refresh_token
            if not isinstance(refresh_token, str) or not refresh_token:
                raise AuthenticationError("refresh_token_not_returned")
            granted = credentials.granted_scopes
            if granted is not None and not set(GMAIL_SCOPES).issubset(granted):
                raise AuthenticationError("gmail_access_not_granted")
            return GmailCredentials.from_mapping(
                {
                    "client_id": self._client["client_id"],
                    "client_secret": self._client["client_secret"],
                    "refresh_token": refresh_token,
                    "token_uri": GOOGLE_TOKEN_URI,
                    "scopes": list(GMAIL_SCOPES),
                }
            )
        except AuthenticationError:
            raise
        except Exception:
            raise AuthenticationError("oauth_token_exchange_failed") from None
