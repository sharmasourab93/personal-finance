"""Check where the S3 path and the password of a label come from."""

from unittest.mock import Mock

import pytest

from email_reader.core.contracts import StatementSettingsProvider
from email_reader.core.errors import DynamoDBError, EmailReaderError
from email_reader.core.models import StatementSettings
from email_reader.dynamodb import EmailReaderDynamoDBApi
from email_reader.dynamodb.label_settings import LabelSettingsProvider

_CONNECTION = {"connection_id": "connection"}
_MISSING = object()


def _row(path=_MISSING, *, name="label", connection="connection"):
    row = {"connection_id": connection, "label_id": "1", "Label_Name": name}
    return row if path is _MISSING else {**row, "s3_path": path}


def _provider(rows, *, ssm=StatementSettings("pass", "old/path"), table="t"):
    dynamodb = Mock(spec=EmailReaderDynamoDBApi)
    dynamodb.get_items.return_value = rows
    passwords = Mock(spec_set=StatementSettingsProvider)
    passwords.get_settings.return_value = ssm
    return dynamodb, LabelSettingsProvider(
        dynamodb, table_name=table, passwords=passwords
    )


@pytest.mark.parametrize(
    "ssm",
    [StatementSettings("pass", "old/path"), StatementSettings("pass")],
)
def test_the_table_gives_the_path_and_ssm_the_password(ssm):
    _, provider = _provider([_row("new/path")], ssm=ssm)

    assert provider.get_settings(_CONNECTION, "label") == StatementSettings(
        "pass", "new/path"
    )


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [_row()],
        [_row(None)],
        [_row("new/path", name="label/child")],
        [_row("new/path", connection="other")],
    ],
)
def test_a_label_without_a_path_still_uses_ssm(rows):
    _, provider = _provider(rows)

    assert provider.get_settings(_CONNECTION, "label") == StatementSettings(
        "pass", "old/path"
    )


@pytest.mark.parametrize(
    "rows",
    [
        [_row("")],
        [_row(" ")],
        [_row(7)],
        [_row("/absolute")],
        [_row("a/../b")],
        [_row("a/b"), _row("a/c")],
        [_row("a/b"), _row()],
    ],
)
def test_an_invalid_or_unclear_path_never_falls_back(rows):
    _, provider = _provider(rows)

    with pytest.raises(EmailReaderError) as failure:
        provider.get_settings(_CONNECTION, "label")

    assert failure.value.code == "invalid_statement_s3_prefix"


def test_a_failed_read_never_falls_back():
    dynamodb, provider = _provider([])
    dynamodb.get_items.side_effect = DynamoDBError("dynamodb_request_failed")

    with pytest.raises(DynamoDBError):
        provider.get_settings(_CONNECTION, "label")


def test_a_retry_sees_a_corrected_path():
    dynamodb, provider = _provider([_row("wrong/path")])
    provider.get_settings(_CONNECTION, "label")
    dynamodb.get_items.return_value = [_row("right/path")]

    settings = provider.get_settings(_CONNECTION, "label")

    assert settings.s3_prefix == "right/path"


def test_without_a_table_name_only_ssm_is_used():
    dynamodb, provider = _provider([_row("new/path")], table="")

    assert provider.get_settings(_CONNECTION, "label").s3_prefix == "old/path"
    dynamodb.get_items.assert_not_called()
