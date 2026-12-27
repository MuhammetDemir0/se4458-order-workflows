"""Shared DynamoDB plumbing: keys, error translation and transactions."""

from contextlib import contextmanager

from botocore.exceptions import BotoCoreError, ClientError

from orderlib import aws
from orderlib.errors import TransientError
from orderlib.util import ORDER_SK, PAYMENT_SK

RETRYABLE_CODES = {
    "InternalServerError",
    "InternalError",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "ServiceUnavailable",
    "SlowDown",
    "ThrottlingException",
    "TransactionConflictException",
    "TransactionInProgressException",
}
RETRYABLE_CANCEL_CODES = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"}
CONDITION_FAILED = "ConditionalCheckFailed"


class TransactionCancelled(Exception):
    """A condition of the transaction failed. ``reasons`` has one code per action."""

    def __init__(self, reasons):
        super().__init__(str(reasons))
        self.reasons = reasons

    def failed(self, index: int) -> bool:
        return index < len(self.reasons) and self.reasons[index] == CONDITION_FAILED


def header_key(order_id: str) -> dict:
    return {"orderId": order_id, "sk": ORDER_SK}


def payment_key(order_id: str) -> dict:
    return {"orderId": order_id, "sk": PAYMENT_SK}


@contextmanager
def translate_errors():
    """Turn temporary AWS errors into TransientError, the name the Retry rules match."""
    try:
        yield
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in RETRYABLE_CODES:
            raise TransientError(f"AWS temporarily unavailable: {code}") from exc
        raise
    except BotoCoreError as exc:  # connection problems and timeouts
        raise TransientError(f"AWS could not be reached: {type(exc).__name__}") from exc


def is_condition_failure(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def transact(actions: list[dict]) -> None:
    """Run one all-or-nothing transaction; raises TransactionCancelled or TransientError."""
    with translate_errors():
        try:
            aws.ddb_client().transact_write_items(TransactItems=actions)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = [r.get("Code", "None") for r in exc.response.get("CancellationReasons", [])]
            if any(r in RETRYABLE_CANCEL_CODES for r in reasons):
                raise TransientError(f"Transaction conflicted with another one: {reasons}") from exc
            raise TransactionCancelled(reasons) from exc
