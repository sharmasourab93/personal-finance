"""Mocks that reject AWS operations the real SDK client does not have."""

from functools import lru_cache
from unittest.mock import Mock

import botocore.session


@lru_cache
def _operations(service: str) -> tuple[str, ...]:
    # Building a client reads the SDK's local files and never connects.
    client = botocore.session.get_session().create_client(
        service,
        region_name="us-east-1",
        aws_access_key_id="synthetic-test-key",
        aws_secret_access_key="synthetic-test-secret",
    )
    return tuple(name for name in dir(client) if not name.startswith("_"))


def aws_client(service: str) -> Mock:
    """Return a mock limited to the public methods of one AWS client."""
    return Mock(spec=_operations(service))
