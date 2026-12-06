"""Generic DynamoDB operations and the separate email persistence boundary."""

from email_reader.core.errors import (
    DynamoDBConditionFailedError,
    DynamoDBError,
    PersistenceNotConfiguredError,
)
from email_reader.dynamodb.dynamodb_api import DynamoDBApi, QueryPage
from email_reader.dynamodb.email_repository import DynamoDBEmailRepository
from email_reader.dynamodb.email_reader_dynamodb_api import EmailReaderDynamoDBApi

__all__ = [
    "DynamoDBApi",
    "DynamoDBConditionFailedError",
    "DynamoDBEmailRepository",
    "DynamoDBError",
    "EmailReaderDynamoDBApi",
    "PersistenceNotConfiguredError",
    "QueryPage",
]
