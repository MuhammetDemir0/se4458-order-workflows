"""Interfaces between the business services and the outside world.

Services depend only on these protocols. The DynamoDB and S3 implementations are in
``orderlib.repositories`` and are injected by each function's handler; unit tests inject
simple fakes instead.
"""

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Protocol


class CustomerRepository(Protocol):
    def get(self, customer_id: str) -> dict | None: ...


class ProductRepository(Protocol):
    def get(self, product_id: str) -> dict | None: ...


class OrderRepository(Protocol):
    def get(self, order_id: str) -> dict | None: ...

    def get_items(self, order_id: str) -> list[dict]: ...

    def create(self, header: dict) -> bool:
        """Create the order header; False when the orderId already exists."""

    def record_duplicate(self, order_id: str, source_key: str, execution_arn: str, now: str) -> None: ...

    def record_notification(self, order_id: str, status: str, now: str, location: str | None = None, note: str | None = None) -> None: ...

    def find_processed(self, start: datetime, end: datetime) -> Iterable[dict]:
        """Orders whose final status was reached in [start, end)."""


class InventoryRepository(Protocol):
    """Stock movements. Each call is one transaction together with the order header."""

    def reserve(self, order_id: str, execution_arn: str, pricing: dict, now: str) -> None:
        """Raises StockConditionFailed / OrderConditionFailed; then nothing was changed."""

    def commit(self, order_id: str, items: list[dict], now: str) -> None: ...

    def close(self, header: dict, items: list[dict], status: str, details: dict, now: str) -> None:
        """Set REJECTED/FAILED and release the reservation, if there is one."""


class PaymentRepository(Protocol):
    def get(self, order_id: str) -> dict | None: ...

    def start_attempt(self, order_id: str, amount: Decimal, currency: str, method: str, now: str) -> dict: ...

    def record_temporary_error(self, order_id: str, message: str, now: str) -> None: ...

    def capture(self, order_id: str, payment_id: str, now: str) -> None: ...

    def decline(self, order_id: str, reason: str, now: str) -> None: ...

    def refund(self, order_id: str, reason: str, now: str) -> None: ...


class PaymentGateway(Protocol):
    def charge(self, order_id: str, amount: Decimal, token: str | None, attempt: int) -> str:
        """Return a payment id, or raise PaymentGatewayTemporaryError / PaymentDeclinedError."""


class OrderFileStore(Protocol):
    def read(self, bucket: str, key: str, max_bytes: int) -> bytes | None:
        """Return the file content, or None when it is larger than ``max_bytes``."""


class NotificationOutbox(Protocol):
    def send(self, order_id: str, status: str, message: dict) -> str:
        """Deliver the message and return its location."""
