"""Exercise deterministic, collision-resistant email storage routing."""

import hashlib
import json
from datetime import datetime, timezone

import pytest

from email_reader.core.errors import EmailReaderError
from email_reader.core.models import DocumentRoute, EmailAttachment
from email_reader.core.routing import (
    DocumentRouter,
    email_json_destination,
    email_pdf_destination,
    load_label_rules,
)


def route(label="statements", priority=0, folder="Bank/Card statements"):
    return DocumentRoute(label, "bank", "statement", folder, label, priority)


@pytest.fixture
def router():
    return DocumentRouter(
        {" Gmail ": [route("A", 2), route("B", 1), route("C", 1)]},
        bucket="test-bucket",
        metadata_prefix="/raw metadata/",
        processed_prefix="/processed/",
    )


def test_rules_pick_defaults_and_allow_explicit_alias_and_priority():
    payload = {
        "default": {"source": "bank", "document_type": "pdf", "folder": "one"},
        "priority": {
            "source": "bank",
            "document_type": "pdf",
            "folder": "two",
            "password_alias": "same",
            "priority": -1.5,
        },
    }

    assert load_label_rules(json.dumps(payload)) == (
        DocumentRoute("default", "bank", "pdf", "one", "default", 0),
        DocumentRoute("priority", "bank", "pdf", "two", "same", -1.5),
    )


@pytest.mark.parametrize(
    "configuration", [None, "", " ", "{", "[]", "{}", "null"]
)
def test_rejects_non_configuration_json(configuration):
    with pytest.raises(EmailReaderError) as failure:
        load_label_rules(configuration)

    assert failure.value.code == "invalid_label_configuration"


@pytest.mark.parametrize(
    ("label", "rule", "reason"),
    [
        ("", {}, "invalid_label_configuration"),
        ("label", None, "invalid_label_configuration"),
        (
            "label",
            {"source": "", "document_type": "pdf", "folder": "a"},
            "invalid_label_configuration",
        ),
        (
            "label",
            {"source": "bank", "document_type": 1, "folder": "a"},
            "invalid_label_configuration",
        ),
        (
            "label",
            {"source": "bank", "document_type": "pdf"},
            "invalid_label_configuration",
        ),
    ],
)
def test_rejects_invalid_required_rule_fields(label, rule, reason):
    with pytest.raises(EmailReaderError) as failure:
        load_label_rules(json.dumps({label: rule}))

    assert failure.value.code == reason


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"password_alias": ""}, "invalid_password_alias"),
        ({"password_alias": 1}, "invalid_password_alias"),
        ({"priority": True}, "invalid_label_priority"),
        ({"priority": "2"}, "invalid_label_priority"),
        ({"priority": float("nan")}, "invalid_label_priority"),
        ({"priority": float("inf")}, "invalid_label_priority"),
        ({"folder": "/absolute"}, "invalid_folder_configuration"),
        ({"folder": "a//b"}, "invalid_folder_configuration"),
        ({"folder": "a/../b"}, "invalid_folder_configuration"),
        ({"folder": "a\\b"}, "invalid_folder_configuration"),
    ],
)
def test_rejects_invalid_rule_options(changes, reason):
    values = {
        "source": "bank",
        "document_type": "pdf",
        "folder": "valid",
        **changes,
    }
    with pytest.raises(EmailReaderError) as failure:
        load_label_rules(json.dumps({"label": values}))

    assert failure.value.code == reason


@pytest.mark.parametrize(
    ("providers", "bucket", "metadata", "processed", "reason"),
    [
        ({}, "", "meta", "outputs", "s3_configuration_missing"),
        ({}, "bucket", "", "outputs", "invalid_folder_configuration"),
        ({}, "bucket", "same", "same", "overlapping_s3_prefixes"),
        ({}, "bucket", "some/meta", "some", "overlapping_s3_prefixes"),
        ({}, "bucket", "some", "some/meta", "overlapping_s3_prefixes"),
        (
            {" ": [route()]},
            "bucket",
            "meta",
            "outputs",
            "invalid_email_provider",
        ),
        (
            {"gmail": [], "second": [route()]},
            "bucket",
            "meta",
            "outputs",
            "invalid_label_configuration",
        ),
        (
            {"gmail": [route(), route()]},
            "bucket",
            "meta",
            "outputs",
            "invalid_label_configuration",
        ),
        (
            {"gmail": [route()], " GMAIL ": [route()]},
            "bucket",
            "meta",
            "outputs",
            "duplicate_email_provider",
        ),
    ],
)
def test_router_rejects_ambiguous_configuration(
    providers, bucket, metadata, processed, reason
):
    with pytest.raises(EmailReaderError) as failure:
        DocumentRouter(
            providers,
            bucket=bucket,
            metadata_prefix=metadata,
            processed_prefix=processed,
        )

    assert failure.value.code == reason


def test_route_selection_normalizes_provider_and_breaks_priority_ties(router):
    assert router.labels_for("gMaIl") == ("A", "B", "C")
    assert router.select_route(
        " gMail ", ["A", "C", "B", "B", "unknown"]
    ) == route("B", 1)
    with pytest.raises(EmailReaderError) as labels_failure:
        router.labels_for("missing")
    with pytest.raises(EmailReaderError) as select_failure:
        router.select_route("gmail", ["missing"])

    assert labels_failure.value.code == "provider_routing_not_configured"
    assert select_failure.value.code == "no_configured_label"


def test_snapshot_encodes_identifiers_as_single_safe_components(router):
    assert router.destination_snapshot("user/name", "..", "m?#", route()) == {
        "bucket": "test-bucket",
        "key_prefix": "processed/user%2Fname/%2E%2E/Bank/Card%20statements/m%3F%23",
    }


def test_metadata_revision_uses_payload_not_input_order_or_own_key(router):
    source = {
        "user_id": "test-user",
        "connection_id": "conn",
        "message_id": "id",
        "labels": ["statement"],
        "metadata_s3_key": "previous",
    }
    reordered = dict(reversed(list(source.items())))
    reordered["metadata_s3_key"] = "new"
    destination = router.metadata_destination(source)

    assert router.metadata_destination(reordered) == destination
    assert (
        router.metadata_destination({**source, "labels": ["other"]})
        != destination
    )
    assert destination["bucket"] == "test-bucket"
    assert destination["key"].startswith("raw%20metadata/test-user/conn/id/")
    assert destination["key"].endswith(".json")
    assert source["metadata_s3_key"] == "previous"


@pytest.mark.parametrize(
    "changes",
    [{"message_id": ""}, {"detail": object()}, {"detail": float("nan")}],
)
def test_metadata_route_requires_valid_identity_and_json(router, changes):
    metadata = {
        "user_id": "u",
        "connection_id": "c",
        "message_id": "m",
        **changes,
    }
    with pytest.raises(EmailReaderError) as failure:
        router.metadata_destination(metadata)

    assert failure.value.code == "invalid_email_metadata"
    assert failure.value.__suppress_context__


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"bucket": "", "key_prefix": "some"},
        {"bucket": "b", "key_prefix": None},
        {"bucket": "b", "key_prefix": "/start"},
        {"bucket": "b", "key_prefix": "end/"},
        {"bucket": "b", "key_prefix": "bad?"},
        {"bucket": "b", "key_prefix": "bad#"},
    ],
)
def test_pdf_snapshot_rejects_ambiguous_keys(router, snapshot):
    with pytest.raises(EmailReaderError) as failure:
        router.pdf_destination(
            snapshot,
            EmailAttachment("attachment", "file.pdf", "application/pdf"),
        )

    assert failure.value.code == "invalid_destination_snapshot"


def test_snapshot_preserves_bucket_and_escapes_filename(router):
    attachment = EmailAttachment(
        "attachment", "example/file.PDF", "application/pdf"
    )
    digest = hashlib.sha256(b"attachment").hexdigest()
    assert router.pdf_destination(
        {"bucket": "saved-bucket", "key_prefix": "saved/prefix"}, attachment
    ) == {
        "bucket": "saved-bucket",
        "key": f"saved/prefix/{digest}-example%2Ffile.pdf",
    }


@pytest.mark.parametrize("prefix", ["statements/SBICC", "statements/SBICC/"])
def test_statement_filename_stays_directly_under_its_configured_prefix(prefix):
    attachment = EmailAttachment(
        "attachment", "file%/?# name.PDF", "application/pdf"
    )

    assert email_pdf_destination("bucket", prefix, attachment) == {
        "bucket": "bucket",
        "key": "statements/SBICC/file%25%2F%3F%23 name.pdf",
    }
    assert email_pdf_destination(
        "bucket", prefix, attachment, collision_suffix="abc123"
    ) == {
        "bucket": "bucket",
        "key": "statements/SBICC/file%25%2F%3F%23 name-abc123.pdf",
    }


@pytest.mark.parametrize(
    ("prefix", "filename", "reason"),
    [
        (None, "file.pdf", "statement_route_not_configured"),
        ("", "file.pdf", "invalid_statement_s3_prefix"),
        ("/absolute", "file.pdf", "invalid_statement_s3_prefix"),
        ("x//y", "file.pdf", "invalid_statement_s3_prefix"),
        ("x/../y", "file.pdf", "invalid_statement_s3_prefix"),
        ("x\\y", "file.pdf", "invalid_statement_s3_prefix"),
        ("x#y", "file.pdf", "invalid_statement_s3_prefix"),
        ("x\ty", "file.pdf", "invalid_statement_s3_prefix"),
        ("valid", ".", "invalid_attachment_filename"),
        ("valid", "..", "invalid_attachment_filename"),
        ("valid", "bad\n.pdf", "invalid_attachment_filename"),
    ],
)
def test_statement_key_rejects_invalid_prefix_or_filename(
    prefix, filename, reason
):
    with pytest.raises(EmailReaderError) as failure:
        email_pdf_destination(
            "bucket",
            prefix,
            EmailAttachment("id", filename, "application/pdf"),
        )

    assert failure.value.code == reason


@pytest.mark.parametrize("collision_suffix", [None, "abc123"])
def test_statement_key_uses_default_name_and_enforces_utf8_byte_limit(
    collision_suffix,
):
    def key(filename):
        return email_pdf_destination(
            "bucket",
            "prefix",
            EmailAttachment("id", filename, "application/pdf"),
            collision_suffix=collision_suffix,
        )["key"]

    suffix = f"-{collision_suffix}" if collision_suffix else ""
    assert key(None) == f"prefix/document{suffix}.pdf"
    assert key("statement") == f"prefix/statement{suffix}.pdf"
    fixed_size = len(key("a.pdf").encode("utf-8")) - 1
    stem = "a" * (1024 - fixed_size - 2) + "\u00e9"
    assert len(key(stem + ".pdf").encode("utf-8")) == 1024

    with pytest.raises(EmailReaderError) as failure:
        key(stem + "a.pdf")

    assert failure.value.code == "invalid_attachment_filename"


def test_json_key_uses_processing_month_and_checks_the_utf8_byte_boundary():
    when = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
    identity = {"connection_id": "account", "message_id": "synthetic/message"}

    short_key = email_json_destination("bucket", "x", identity, when)["key"]
    prefix = "x" * (1024 - len(short_key) - 1) + "\u00e9"
    key = email_json_destination("bucket", prefix, identity, when)["key"]
    assert len(key.encode("utf-8")) == 1024
    assert key.startswith(prefix + "/transactions/2026/Dec/")
    assert key.endswith(".json")
    assert "synthetic/message" not in key
    assert (
        email_json_destination("bucket", prefix + "/", identity, when)["key"]
        == key
    )
    assert (
        email_json_destination(
            "bucket", prefix, identity | {"connection_id": "other"}, when
        )["key"]
        != key
    )

    with pytest.raises(EmailReaderError, match="invalid_statement_s3_prefix"):
        email_json_destination("bucket", prefix + "x", identity, when)


@pytest.mark.parametrize(
    "prefix",
    [
        "root",
        "root/Vested",
        "root/statements/investments/vested",
        "root/statements/other",
        "root/statements/Vested",
        "root/statements/investements/Vested",
        "root/statements/investments/Vested/more",
        "root/statements/investments",
        "root/statements/investments/nps",
    ],
)
def test_investment_emails_need_a_folder_that_book_keeper_reads(prefix):
    when = datetime(2026, 8, 12, tzinfo=timezone.utc)
    identity = {"connection_id": "account", "message_id": "synthetic"}
    with pytest.raises(EmailReaderError, match="invalid_statement_s3_prefix"):
        email_json_destination(
            "bucket", prefix, identity, when, investment=True
        )
