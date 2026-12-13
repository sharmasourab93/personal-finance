"""Execute statements with the Aurora Data API using the Lambda configuration."""

import json
import os
from typing import Any

import boto3
from botocore.config import Config


class AuroraClient:
    """Use the configured Secrets Manager ARN to authenticate statements."""

    def __init__(self) -> None:
        keys = ("region", "cluster_arn", "database_name", "secret_arn")
        value = os.environ.get("AURORA_CONNECTION", "")
        if value.startswith("/"):
            parameter = boto3.client("ssm").get_parameter(
                Name=value, WithDecryption=True
            )["Parameter"]
            if parameter.get("Type") != "SecureString":
                raise ValueError("The Aurora connection parameter must be a SecureString")
            value = parameter["Value"]

        try:
            connection = json.loads(value)
        except ValueError:
            raise ValueError("AURORA_CONNECTION must resolve to a JSON object") from None

        if not isinstance(connection, dict) or any(
            not isinstance(connection.get(key), str) or not connection[key].strip()
            for key in keys
        ):
            raise ValueError("AURORA_CONNECTION is missing required connection fields")

        self._request = {
            "resourceArn": connection["cluster_arn"],
            "database": connection["database_name"],
            "secretArn": connection["secret_arn"],
        }
        self._client = boto3.client(
            "rds-data",
            region_name=connection["region"],
            config=Config(retries={"total_max_attempts": 1}),
        )

    def execute_statement(
        self, sql: str, *, parameters: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Execute one statement with optional bound SQL parameters."""
        return self._client.execute_statement(
            **self._request, sql=sql, parameters=parameters or []
        )
