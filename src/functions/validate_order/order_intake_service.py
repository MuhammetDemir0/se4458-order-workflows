"""Order intake: turn an uploaded file into a normalised order or a list of errors.

It has no side effects. Business-invalid input is a *result* (``valid: false``), not an
exception, so the workflow can persist the rejection. Only technical problems raise.
"""

import hashlib

from order_validator import MAX_FILE_BYTES, parse_and_validate

from orderlib.ports import OrderFileStore
from orderlib.util import canonical_hash, log


class OrderIntakeService:
    def __init__(self, files: OrderFileStore):
        self._files = files

    def read_order(self, bucket: str, key: str, etag: str) -> dict:
        raw = self._files.read(bucket, key, MAX_FILE_BYTES)
        if raw is None:
            order, errors = {}, [f"Order file is larger than {MAX_FILE_BYTES} bytes"]
        else:
            order, errors = parse_and_validate(raw)

        order.setdefault("orderId", self._surrogate_id(bucket, key, etag))
        log("order_validated", orderId=order["orderId"], valid=not errors, errors=errors, key=key)
        return {
            "valid": not errors,
            "orderId": order["orderId"],
            "order": order,
            "errors": errors,
            "payloadHash": canonical_hash(order),
            "source": {"bucket": bucket, "key": key, "eTag": etag},
        }

    @staticmethod
    def _surrogate_id(bucket: str, key: str, etag: str) -> str:
        """Id for a rejection without a usable orderId.

        The same S3 object always maps to the same id, so a redelivered event is
        recognised as a duplicate instead of creating a second rejection.
        """
        digest = hashlib.sha256(f"{bucket}/{key}/{etag}".encode()).hexdigest()[:16].upper()
        return f"UNIDENTIFIED-{digest}"
