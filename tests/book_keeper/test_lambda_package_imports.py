"""Check imports from isolated deployment ZIPs without repository path access."""

import ast
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile

SOURCE_ROOT = (
    Path(__file__).resolve().parents[2] / "personal_finance/book_keeper"
)


class LambdaPackageImportTests(TestCase):
    def test_lambda_sources_parse_on_python_313(self) -> None:
        for path in SOURCE_ROOT.rglob("*.py"):
            ast.parse(
                path.read_text(encoding="utf-8-sig"),
                filename=str(path),
                feature_version=(3, 13),
            )

    def check_layout(self, *, flattened: bool) -> None:
        """Build a source-only ZIP and import it in a fresh isolated process."""

        sources = sorted(SOURCE_ROOT.rglob("*.py"))
        module_name = (
            "lambda_handler" if flattened else "book_keeper.lambda_handler"
        )
        script = """
import importlib
import json
import logging
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch
from botocore.exceptions import ReadTimeoutError

root = Path.cwd().resolve()
sys.path.insert(0, str(root))
os.environ['AURORA_CONNECTION'] = '/test/connection'
config = dict(region='ap-south-1', cluster_arn='db', secret_arn='secret', database_name='test')
ssm, api, probe = Mock(), Mock(), Mock()
ssm.get_parameter.return_value = {'Parameter': {'Type':'SecureString', 'Value':json.dumps(config)}}
ready = {'records':[[{'longValue':1}]]}
probe.execute_statement.side_effect = [ReadTimeoutError(endpoint_url='offline'), ready, ready]
with patch('boto3.client', side_effect=[ssm,api,probe]) as clients:
    entry = importlib.import_module(sys.argv[1])
    from book_keeper.book_keeper import BookKeeper
    from book_keeper.statement_readers.statement_extraction_service import StatementExtractionService
    assert entry.BookKeeper is BookKeeper
    assert root in Path(importlib.import_module('book_keeper').__file__).parents
    assert isinstance(entry.BOOK_KEEPER.statement_reader, StatementExtractionService)
    assert entry.BOOK_KEEPER.database_writer.client is entry.AURORA_CLIENT
    # Lambda leaves the root at WARNING, which hid every successful run.
    for name in (entry.__name__, 'book_keeper.book_keeper'):
        assert logging.getLogger(name).isEnabledFor(logging.DEBUG), name
    for name in ('botocore', 'boto3', 'urllib3', 'pdfminer', 'pdfplumber'):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO), name
    probe.execute_statement.assert_called_once()
    assert probe.execute_statement.call_args.kwargs['sql'] == 'SELECT 1'
    probe.close.assert_not_called()
    api.execute_statement.assert_not_called()
    for _ in range(2):
        assert entry.handler({}, None) == {'aurora_connected':True}
    ssm.get_parameter.assert_called_once_with(Name='/test/connection',WithDecryption=True)
    assert clients.call_count == 3
    assert probe.execute_statement.call_count == 3
    assert all(call.kwargs['sql'] == 'SELECT 1' for call in probe.execute_statement.call_args_list)
    api.execute_statement.assert_not_called()
    api.close.assert_not_called()
print('deployment imports and handler OK')
"""
        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_root = Path(temporary_directory)
            archive_path = temporary_root / "deployment.zip"
            extracted_root = temporary_root / "task"
            with ZipFile(archive_path, "w") as archive:
                for source in sources:
                    relative = source.relative_to(SOURCE_ROOT)
                    destination = (
                        relative
                        if flattened
                        else Path("book_keeper") / relative
                    )
                    archive.write(source, destination.as_posix())
            with ZipFile(archive_path) as archive:
                self.assertTrue(
                    all(name.endswith(".py") for name in archive.namelist())
                )
                archive.extractall(extracted_root)

            result = subprocess.run(
                [sys.executable, "-I", "-c", script, module_name],
                cwd=extracted_root,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), "deployment imports and handler OK"
        )

    def test_flattened_zip_with_lambda_handler_at_root(self) -> None:
        self.check_layout(flattened=True)

    def test_zip_retaining_book_keeper_package_directory(self) -> None:
        self.check_layout(flattened=False)
