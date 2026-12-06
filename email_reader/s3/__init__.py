"""Standalone private metadata and readable-PDF object storage."""

from email_reader.s3.s3_api import S3Api, StorageError

__all__ = ["S3Api", "StorageError"]
