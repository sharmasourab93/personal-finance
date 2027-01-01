"""Validate SSM references, pagination, caching, and statement settings."""

import logging
from unittest.mock import Mock, call

import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import StatementSettings
from email_reader.core.secrets import (
    ReferencedPasswordProvider,
    ReferencedStatementSettingsProvider,
    SsmParameterSecretResolver,
)


@pytest.fixture
def ssm():
    return Mock(spec=["get_parameter", "get_parameters_by_path"])


@pytest.mark.parametrize(
    "reference",
    [
        "/test/parameter",
        {"parameter": "/test/parameter"},
        {"parameter_env": "REF"},
    ],
)
def test_parameter_references_resolve_decrypted_json(ssm, reference):
    ssm.get_parameter.return_value = {
        "Parameter": {"Value": '{"value":"test"}'}
    }
    resolver = SsmParameterSecretResolver(ssm, {"REF": "/test/parameter"})

    assert resolver.resolve(reference) == {"value": "test"}
    ssm.get_parameter.assert_called_once_with(
        Name="/test/parameter", WithDecryption=True
    )
    ssm.get_parameters_by_path.assert_not_called()


@pytest.mark.parametrize(
    "reference",
    [
        None,
        [],
        {},
        {"unknown": "name"},
        {"parameter": 2},
        {"path": ""},
        {"path": "/p", "parameter": "/p"},
    ],
)
def test_invalid_reference_performs_no_ssm_io(ssm, reference):
    with pytest.raises(EmailReaderError) as failure:
        SsmParameterSecretResolver(ssm, {}).resolve(reference)

    assert failure.value.code == "invalid_secret_reference"
    assert ssm.mock_calls == []


@pytest.mark.parametrize("kind", ["parameter_env", "path_env"])
@pytest.mark.parametrize("environment", [{}, {"UNSET": ""}])
def test_missing_indirect_reference_does_not_call_ssm(ssm, kind, environment):
    with pytest.raises(EmailReaderError) as failure:
        SsmParameterSecretResolver(ssm, environment).resolve({kind: "UNSET"})

    assert failure.value.code == "ssm_reference_not_configured"
    assert ssm.mock_calls == []


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (None, "invalid_ssm_response"),
        ({"Parameter": None}, "invalid_ssm_response"),
        ({"Parameter": {"Value": 23}}, "invalid_ssm_response"),
        (
            {"Parameter": {"Value": "private-malformed-json"}},
            "invalid_secret_configuration",
        ),
        ({"Parameter": {"Value": "[1, 2]"}}, "invalid_secret_configuration"),
        ({"Parameter": {"Value": "null"}}, "invalid_secret_configuration"),
    ],
)
def test_parameter_response_needs_json_object(ssm, response, reason):
    ssm.get_parameter.return_value = response

    with pytest.raises(EmailReaderError) as failure:
        SsmParameterSecretResolver(ssm, {}).resolve("/test/value")

    assert failure.value.code == reason
    assert "private-" not in str(failure.value)


@pytest.mark.parametrize(
    ("reference", "method", "reason"),
    [
        ("/private-param", "get_parameter", "ssm_parameter_unavailable"),
        (
            {"path": "/private-directory"},
            "get_parameters_by_path",
            "ssm_parameters_unavailable",
        ),
    ],
)
def test_ssm_transport_failures_use_fixed_diagnostics(
    ssm, caplog, reference, method, reason
):
    caplog.set_level(logging.DEBUG, logger="email_reader.core.secrets")
    getattr(ssm, method).side_effect = RuntimeError("private-credential")

    with pytest.raises(EmailReaderError) as failure:
        SsmParameterSecretResolver(ssm, {}).resolve(reference)

    assert failure.value.code == reason
    assert failure.value.__suppress_context__
    assert method in caplog.text
    assert "RuntimeError" in caplog.text
    assert "private-" not in caplog.text


@pytest.mark.parametrize(
    "path", ["relative", "/", "/a//b", "/a/../b", "/a/./b"]
)
def test_invalid_paths_are_rejected_before_io(ssm, path):
    with pytest.raises(EmailReaderError) as failure:
        SsmParameterSecretResolver(ssm, {}).resolve({"path": path})

    assert failure.value.code == "invalid_ssm_path"
    assert ssm.mock_calls == []


def test_path_continues_past_empty_page_and_caches_only_complete_copy(ssm):
    ssm.get_parameters_by_path.side_effect = [
        {
            "Parameters": [{"Name": "/test/path/one", "Value": "first"}],
            "NextToken": "a",
        },
        {"Parameters": [], "NextToken": "b"},
        {"Parameters": [{"Name": "/test/path/nested/two", "Value": "second"}]},
    ]
    resolver = SsmParameterSecretResolver(ssm, {"LOOKUP": "/test/path/"})
    result = resolver.resolve({"path_env": "LOOKUP"})

    assert result == {"one": "first", "nested/two": "second"}
    request = {
        "Path": "/test/path",
        "Recursive": True,
        "WithDecryption": True,
        "MaxResults": 10,
    }
    assert ssm.get_parameters_by_path.call_args_list == [
        call(**request),
        call(**request, NextToken="a"),
        call(**request, NextToken="b"),
    ]
    result["one"] = "changed"
    assert resolver.resolve({"path": "/test/path"})["one"] == "first"
    assert ssm.get_parameters_by_path.call_count == 3


@pytest.mark.parametrize(
    ("pages", "reason"),
    [
        ([None], "invalid_ssm_response"),
        ([{"Parameters": {}}], "invalid_ssm_response"),
        ([{"Parameters": [None]}], "invalid_ssm_response"),
        (
            [{"Parameters": [{"Name": "/wrong/secret", "Value": "value"}]}],
            "invalid_ssm_response",
        ),
        (
            [{"Parameters": [{"Name": "/hierarchy/", "Value": "value"}]}],
            "invalid_ssm_response",
        ),
        (
            [{"Parameters": [{"Name": "/hierarchy/s", "Value": 1}]}],
            "invalid_ssm_response",
        ),
        (
            [{"Parameters": [{"Name": "/hierarchy/s", "Value": "value"}] * 2}],
            "invalid_ssm_response",
        ),
        ([{"NextToken": ""}], "invalid_ssm_pagination"),
        ([{"NextToken": 12}], "invalid_ssm_pagination"),
        (
            [{"NextToken": "same"}, {"NextToken": "same"}],
            "invalid_ssm_pagination",
        ),
        ([{}], "ssm_parameters_unavailable"),
    ],
)
def test_bad_path_pages_are_not_cached_and_can_be_retried(ssm, pages, reason):
    ssm.get_parameters_by_path.side_effect = [
        *pages,
        {"Parameters": [{"Name": "/hierarchy/next", "Value": "ok"}]},
    ]
    resolver = SsmParameterSecretResolver(ssm, {})
    reference = {"path": "/hierarchy"}

    with pytest.raises(EmailReaderError) as failure:
        resolver.resolve(reference)

    assert failure.value.code == reason
    assert resolver.resolve(reference) == {"next": "ok"}
    assert ssm.get_parameters_by_path.call_count == len(pages) + 1


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, StatementSettings()),
        ({"selected": ""}, StatementSettings()),
        ({"selected": "legacy"}, StatementSettings(password="legacy")),
        (
            {"selected": ["pass", "bucket/path"]},
            StatementSettings("pass"),
        ),
        ({"selected": ["", "bucket/path"]}, StatementSettings()),
        ({"selected": {"password": "pass"}}, StatementSettings("pass")),
        (
            {"selected": {"s3_prefix": "bucket/path"}},
            StatementSettings(),
        ),
        (
            {"selected": {"password": "pass", "s3_prefix": "bucket/path"}},
            StatementSettings("pass"),
        ),
    ],
)
def test_statement_settings_accept_supported_formats(payload, expected):
    secrets = Mock(spec=SsmParameterSecretResolver)
    secrets.resolve.return_value = payload
    provider = ReferencedStatementSettingsProvider(secrets)
    reference = {"parameter": "/statement-settings"}

    assert (
        provider.get_settings({"password_reference": reference}, "selected")
        == expected
    )
    secrets.resolve.assert_called_once_with(reference)


@pytest.mark.parametrize(
    "entry",
    [
        None,
        1,
        [],
        ["secret"],
        ["secret", "prefix", 2],
        {},
        [7, "prefix"],
        {"s3_prefix": "p", "password": None},
        {"s3_prefix": "p", "password": 7},
        {"s3_prefix": "p", "unknown": "extra"},
    ],
)
def test_statement_settings_reject_malformed_entries(entry):
    secrets = Mock(spec=SsmParameterSecretResolver)
    secrets.resolve.return_value = {"selected": entry}
    provider = ReferencedStatementSettingsProvider(secrets)

    with pytest.raises(EmailReaderError) as failure:
        provider.get_settings(
            {"password_reference": "/statements"}, "selected"
        )

    assert failure.value.code == "invalid_statement_configuration"


def test_missing_password_reference_is_optional_until_password_required():
    secrets = Mock(spec=SsmParameterSecretResolver)
    provider = ReferencedPasswordProvider(secrets)
    assert provider.get_settings({}, "selected") == StatementSettings()

    with pytest.raises(EmailReaderError) as failure:
        provider.get_password({}, "selected")

    assert failure.value.code == "pdf_password_unavailable"
    secrets.resolve.assert_not_called()


def test_password_only_provider_returns_password_from_current_settings():
    secrets = Mock(spec=SsmParameterSecretResolver)
    secrets.resolve.return_value = {"selected": ["value", "path"]}

    assert (
        ReferencedPasswordProvider(secrets).get_password(
            {"password_reference": "/statements"}, "selected"
        )
        == "value"
    )
