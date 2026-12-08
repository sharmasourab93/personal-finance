"""Provide standalone Gmail OAuth and API access.

Use ``GMAIL_CREDENTIALS_JSON`` or the three individual variables
``GMAIL_CLIENT_ID``, ``GMAIL_CLIENT_SECRET`` and ``GMAIL_REFRESH_TOKEN``.
``GMAIL_CONNECTION_ID`` identifies the account and defaults to ``default``.
Resolve secret references in the hosting application before supplying
credentials to this package.

``GmailReader.get_message`` returns one flat metadata object and ``get_list``
returns matching objects across all pages. Summary requests project MIME
types, filenames and headers to a maximum depth of 32. The reader rechecks
unread and attachment filters against the fetched message. Use
``read_message`` and ``read_attachment`` for attachment extraction.

Discovery resolves one label name and scopes listing and history requests
to that label. The caller stores each connection and label's checkpoint.

``GmailOAuth`` creates consent requests and validates callbacks. The host
owns session storage and token persistence.
"""

from email_reader.core.errors import AuthenticationError, GmailReaderError
from email_reader.gmail.authentication import (
    GmailAuthenticator,
    GmailCredentials,
)
from email_reader.gmail.gmail_reader import GmailReader
from email_reader.gmail.oauth import AuthorizationRequest, GmailOAuth
from email_reader.gmail.response import (
    FlatMessageResponse,
    ResponseMethod,
    flat_message_response,
)

__all__ = [
    "AuthenticationError",
    "AuthorizationRequest",
    "FlatMessageResponse",
    "GmailAuthenticator",
    "GmailCredentials",
    "GmailOAuth",
    "GmailReader",
    "GmailReaderError",
    "ResponseMethod",
    "flat_message_response",
]
