"""Generic DynamoDB operations and email discovery storage."""

from email_reader.core.errors import DynamoDBConditionFailedError, DynamoDBError
from email_reader.dynamodb.dynamodb_api import DynamoDBApi, QueryPage
from email_reader.dynamodb.email_reader_dynamodb_api import EmailReaderDynamoDBApi

__all__ = [
    "DynamoDBApi",
    "DynamoDBConditionFailedError",
    "DynamoDBError",
    "EmailReaderDynamoDBApi",
    "QueryPage",
]
