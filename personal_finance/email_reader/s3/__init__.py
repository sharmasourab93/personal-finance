"""Standalone private metadata and readable-PDF object storage."""

from email_reader.core.errors import StorageError
from email_reader.s3.s3_api import S3Api

__all__ = ["S3Api", "StorageError"]
