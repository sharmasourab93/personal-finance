"""Document storage adapters for statement inputs."""

from book_keeper.statement_readers.storage.document_store import DocumentStore
from book_keeper.statement_readers.storage.document_store_factory import (
    DocumentStoreFactory,
)
from book_keeper.statement_readers.storage.local_document_store import (
    LocalDocumentStore,
)
from book_keeper.statement_readers.storage.s3_document_store import (
    S3DocumentStore,
)

__all__ = [
    "DocumentStore",
    "DocumentStoreFactory",
    "LocalDocumentStore",
    "S3DocumentStore",
]
