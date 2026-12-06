"""Standalone Gmail OAuth and API access; no AWS or persistence dependencies.

Authorized environment configuration:
  GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN
  or GMAIL_CREDENTIALS_JSON containing those fields.
  GMAIL_CONNECTION_ID optionally names the account (default: default).

Example:
  reader = GmailReader.from_environment()
  labels = reader.get_labels("default")
  messages = reader.get_list("default", "Bank/ICICI")
  message = reader.get_message("default", message_id, label="Bank/ICICI")

get_message returns one flat metadata object; get_list returns a plain list of
the same objects after consuming all matching pages. A shared response decorator
adds method, UTC processed_timestamp, user_id (temporary default sourab),
connection_id and the full selected label. It formats received times, headers,
identifiers and verified read/attachment flags without returning MIME content.
Summary reads project only MIME types, filenames and headers, excluding every
body/data field. Nested structures use at most four projection depths, to depth 32;
SDK transport retries remain bounded separately. Incomplete structures fail
explicitly instead of producing a false flag.
Unread and attachment filters are checked again against the fetched message.
received_at_local uses the runtime's timezone and includes its UTC offset.
Low-level get_message_metadata/list_messages remain raw Gmail operations, and
read_message/read_attachment remain the separate attachment-extraction interface.

Message discovery accepts one label string, never a list of label names.
resolve_label_id resolves one name; the legacy resolve_label_ids wrapper also
requires exactly one name. Listing and history requests stay within that label.
The caller stores separate synchronization checkpoints for each connection/label.
Listing the label catalog resolves names only; it does not scan email messages.

GmailOAuth.begin_authorization creates a consent URL and session state.
GmailOAuth.complete_authorization validates a callback and returns credentials.
The hosting application owns session storage and token persistence. The local
authorize CLI opens a loopback browser flow and explicitly writes the local file.

SSM parameter references are resolved by the Lambda integration layer before
supplying credentials; neither GmailReader nor its authenticator imports AWS SDKs.
"""

from email_reader.core.errors import AuthenticationError, GmailReaderError
from email_reader.gmail.authentication import GmailAuthenticator, GmailCredentials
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
