"""Identities shared by the ingestion handler and the source writer."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MessageReceipt:
    queue_arn: str
    message_id: str
    receive_count: int


@dataclass(frozen=True, slots=True)
class StatementRevision:
    bucket: str
    key: str
    version_id: str

    @property
    def location(self) -> str:
        return f"s3://{self.bucket}/{self.key}"


@dataclass(frozen=True, slots=True)
class StatementClaim:
    statement_uuid: str
    token: str
