"""Password configuration contract using synthetic secrets and Lambda-like env."""

from __future__ import annotations

import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from book_keeper.statement_readers.api import (
    build_default_service,
    extract_transactions,
)
from book_keeper.statement_readers.exceptions import DocumentReadError
from book_keeper.statement_readers.models.financial_transaction import (
    FinancialTransaction,
)
from book_keeper.statement_readers.models.statement_input import StatementInput
from book_keeper.statement_readers.models.statement_result import (
    StatementResult,
)
from book_keeper.statement_readers.passwords.environment_password_provider import (
    EnvironmentPasswordProvider,
)
from book_keeper.statement_readers.passwords.local_config_password_provider import (
    LocalConfigPasswordProvider,
)
from book_keeper.statement_readers.passwords.mapping_password_provider import (
    MappingPasswordProvider,
)
from book_keeper.statement_readers.passwords.password_request import (
    PasswordRequest,
)


class PasswordConfigurationTests(TestCase):
    """Exercise env decoding, source priority, dictionary injection, and isolation."""

    def setUp(self) -> None:
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.request = PasswordRequest(
            StatementInput(
                "s3://synthetic-bucket/SBI-CC/statement.pdf",
                b"synthetic",
            )
        )

    def test_env_preserves_dictionary_values_ranks_and_deduplicates(
        self,
    ) -> None:
        passwords = {
            "generic": "fallback-password",
            "SBI-CC": ' spaces + slash\\ quote" unicode-₹ ',
            "duplicate": "fallback-password",
            "empty": "",
        }
        os.environ["STATEMENT_PASSWORDS"] = json.dumps(passwords)
        with patch.object(
            Path, "read_text", side_effect=AssertionError("No file access")
        ):
            candidates = EnvironmentPasswordProvider().get_password_candidates(
                self.request
            )
        self.assertEqual(candidates[0].provider_key, "SBI-CC")
        self.assertEqual(candidates[0].secret, passwords["SBI-CC"])
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[1].secret, passwords["generic"])

    def test_opaque_source_retains_all_unique_fallbacks(self) -> None:
        request = PasswordRequest(StatementInput("opaque.pdf", b""))
        candidates = MappingPasswordProvider(
            {"z": "second", "a": "first"}
        ).get_password_candidates(request)
        self.assertEqual([c.provider_key for c in candidates], ["a", "z"])

    def test_absent_env_and_empty_dictionary_do_not_require_file(self) -> None:
        with patch.object(
            Path, "read_text", side_effect=AssertionError("No file access")
        ):
            provider = EnvironmentPasswordProvider()
            self.assertEqual(
                provider.get_password_candidates(self.request), []
            )
            os.environ["STATEMENT_PASSWORDS"] = "{}"
            self.assertEqual(
                provider.get_password_candidates(self.request), []
            )

    def test_unrelated_environment_variables_are_never_pdf_passwords(
        self,
    ) -> None:
        os.environ["AWS_SECRET_ACCESS_KEY"] = "synthetic-aws-secret"
        os.environ["UNRELATED_PASSWORD"] = "unrelated-secret"
        self.assertEqual(
            EnvironmentPasswordProvider().get_password_candidates(
                self.request
            ),
            [],
        )

    def test_invalid_env_json_and_non_object_values_fail_without_echoing_secrets(
        self,
    ) -> None:
        for raw in (
            '{"SBI-CC":"private-marker"',
            '"private-marker"',
            '["private-marker"]',
            "null",
            "",
        ):
            with self.subTest(value_kind=raw[:1]):
                os.environ["STATEMENT_PASSWORDS"] = raw
                with self.assertRaises(DocumentReadError) as caught:
                    EnvironmentPasswordProvider().get_password_candidates(
                        self.request
                    )
                self.assertNotIn("private-marker", str(caught.exception))

    def test_invalid_dictionary_values_are_rejected(self) -> None:
        for value in (
            1,
            None,
            ["private-marker"],
            {"password": "private-marker"},
        ):
            os.environ["STATEMENT_PASSWORDS"] = json.dumps({"SBI-CC": value})
            with self.assertRaises(DocumentReadError) as caught:
                EnvironmentPasswordProvider().get_password_candidates(
                    self.request
                )
            self.assertNotIn("private-marker", str(caught.exception))

    def test_custom_environment_variable(self) -> None:
        os.environ["CUSTOM_PDF_PASSWORDS"] = '{"alias":"synthetic-password"}'
        candidates = EnvironmentPasswordProvider(
            "CUSTOM_PDF_PASSWORDS"
        ).get_password_candidates(self.request)
        self.assertEqual(candidates[0].secret, "synthetic-password")

    def test_dictionary_is_snapshotted_and_explicit_empty_dict_overrides_env(
        self,
    ) -> None:
        passwords = {"alias": "first"}
        provider = MappingPasswordProvider(passwords)
        passwords["alias"] = "second"
        self.assertEqual(
            provider.get_password_candidates(self.request)[0].secret, "first"
        )
        os.environ["STATEMENT_PASSWORDS"] = '{"alias":"environment"}'
        service = build_default_service(passwords={})
        self.assertEqual(
            service._password_provider.get_password_candidates(self.request),
            [],
        )

    def test_explicit_dictionary_overrides_environment(self) -> None:
        os.environ["STATEMENT_PASSWORDS"] = "invalid JSON"
        service = build_default_service(passwords={"SBI-CC": "in-memory"})
        candidates = service._password_provider.get_password_candidates(
            self.request
        )
        self.assertEqual(candidates[0].secret, "in-memory")

    def test_explicit_local_file_overrides_environment(self) -> None:
        os.environ["STATEMENT_PASSWORDS"] = "invalid JSON"
        with patch.object(
            LocalConfigPasswordProvider,
            "_load_config",
            return_value={"SBI-CC": "local"},
        ) as load:
            service = build_default_service(
                config_path="synthetic-config.json"
            )
            candidates = service._password_provider.get_password_candidates(
                self.request
            )
        load.assert_called_once()
        self.assertEqual(candidates[0].secret, "local")

    def test_conflicting_explicit_sources_fail(self) -> None:
        with self.assertRaisesRegex(
            DocumentReadError, "either passwords or config_path"
        ):
            build_default_service(config_path="synthetic.json", passwords={})

    def test_environment_is_read_at_lookup_instead_of_import_time(
        self,
    ) -> None:
        provider = EnvironmentPasswordProvider()
        os.environ["STATEMENT_PASSWORDS"] = '{"alias":"first"}'
        self.assertEqual(
            provider.get_password_candidates(self.request)[0].secret, "first"
        )
        os.environ["STATEMENT_PASSWORDS"] = '{"alias":"second"}'
        self.assertEqual(
            provider.get_password_candidates(self.request)[0].secret, "second"
        )

    def test_lambda_service_passes_environment_password_value_to_pdf_opener(
        self,
    ) -> None:
        os.environ["STATEMENT_PASSWORDS"] = (
            '{"SBI-CC":"synthetic-pdf-password"}'
        )
        service = build_default_service()
        statement = self.request.statement_input
        service._document_store_factory = Mock()
        service._document_store_factory.read.return_value = statement
        document = MagicMock()
        document.__enter__.return_value = document
        document.password_provider_key = "SBI-CC"
        service._pdf_document_reader = Mock()
        service._pdf_document_reader.open.return_value = document
        transaction = FinancialTransaction(
            source_uri=statement.source_uri,
            source_type="credit_card",
            institution="SBI",
            institution_key="sbi_credit_card",
            transaction_date=date(2026, 9, 1),
            description="Synthetic",
            amount=Decimal("1.25"),
            signed_amount=Decimal("1.25"),
            currency="INR",
            direction="debit",
        )
        reader = Mock()
        reader.read.return_value = StatementResult(
            "sbi_credit_card",
            "SBI",
            "credit_card",
            statement.source_uri,
            None,
            [transaction],
        )
        service._reader_registry = Mock()
        service._reader_registry.resolve.return_value = reader
        with patch.object(
            Path, "read_text", side_effect=AssertionError("No file access")
        ):
            result = service.extract_many([statement.source_uri])
        candidates = service._pdf_document_reader.open.call_args.kwargs[
            "password_candidates"
        ]
        self.assertEqual(candidates[0].secret, "synthetic-pdf-password")
        self.assertNotEqual(candidates[0].secret, "config.json")
        self.assertEqual(result["sbi_credit_card"][0]["amount"], 1.25)
        document.__exit__.assert_called_once()

    def test_public_api_forwards_explicit_configuration(self) -> None:
        locations = ["synthetic.pdf"]
        for arguments in (
            {"passwords": {"alias": "synthetic"}},
            {"config_path": "synthetic.json"},
        ):
            with self.subTest(source=next(iter(arguments))):
                with patch(
                    "book_keeper.statement_readers.api.build_default_service"
                ) as build:
                    build.return_value.extract_many.return_value = {}
                    self.assertEqual(
                        extract_transactions(locations, **arguments), {}
                    )
                    build.assert_called_once_with(
                        config_path=arguments.get("config_path"),
                        passwords=arguments.get("passwords"),
                    )
