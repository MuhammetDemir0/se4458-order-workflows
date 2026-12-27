"""Exception types that the state machines react to.

When a Python Lambda raises an exception, Step Functions receives the exception class
name as the error name (``errorType``). Retry and Catch rules in the ASL definitions
match these names, so renaming a class here means updating the state machines too.
"""


class TransientError(Exception):
    """A temporary infrastructure problem (throttling, transaction conflict). Retried."""


class OrderFileNotFoundError(Exception):
    """The S3 object named in the event no longer exists. Not retried."""


class InvalidOrderStateError(Exception):
    """The order record is not in the state a step expects. Not retried."""


class InventoryInconsistencyError(Exception):
    """Reserved stock does not match the order (manual edit or bug). Not retried."""


class PaymentGatewayTemporaryError(Exception):
    """The (simulated) payment provider is temporarily unavailable. Retried with backoff."""


class PaymentDeclinedError(Exception):
    """The (simulated) payment provider declined the payment. Permanent, not retried."""


class NotificationDeliveryError(Exception):
    """The customer notification cannot be delivered (e.g. no e-mail on file). Not retried."""


class InvalidInputError(Exception):
    """A service was called with a missing or malformed field. Not retried."""


class InvalidCatalogDataError(Exception):
    """A product record has no usable price or stock value. Not retried."""


class OrderConditionFailed(Exception):
    """Repository signal: the order record did not meet the condition of a write."""


class StockConditionFailed(Exception):
    """Repository signal: at least one product did not meet the stock condition of a write."""

    def __init__(self, product_ids):
        super().__init__(", ".join(product_ids))
        self.product_ids = list(product_ids)
