"""Order registration: create the order record exactly once.

The orderId is the idempotency key and the repository creates the record atomically, so
even two executions that start at the same moment for the same orderId cannot both
register it: one wins, the other is told it is a duplicate.

The executionArn is stored with the record. If Step Functions retries this step after the
write already succeeded (e.g. the Lambda response was lost), the retry recognises its own
record and continues instead of flagging itself as a duplicate.
"""

from orderlib.ports import OrderRepository
from orderlib.util import RECEIVED, iso, log, utc_now


class OrderRegistrationService:
    def __init__(self, orders: OrderRepository):
        self._orders = orders

    def register(self, order_id, execution_arn, order, valid, errors, payload_hash, source) -> dict:
        now = iso(utc_now())
        header = {
            "orderId": order_id,
            "status": RECEIVED,
            "valid": valid,
            "executionArn": execution_arn,
            "payloadHash": payload_hash,
            "sourceBucket": source.get("bucket"),
            "sourceKey": source.get("key"),
            "receivedAt": now,
            "updatedAt": now,
            "inventoryStatus": "NONE",
            "paymentStatus": "NONE",
            "notificationStatus": "PENDING",
            "duplicateSubmissions": 0,
            "itemCount": len(order.get("items") or []),
        }
        header |= {field: order[field] for field in ("customerId", "paymentMethod", "deliveryType") if order.get(field)}
        if errors:
            header["validationErrors"] = errors

        if self._orders.create(header):
            log("order_registered", orderId=order_id, executionArn=execution_arn)
            return {"duplicate": False, "orderId": order_id}

        existing = self._orders.get(order_id)
        if existing["executionArn"] == execution_arn:
            log("order_registration_replayed", orderId=order_id)
            return {"duplicate": False, "orderId": order_id, "replayed": True}

        self._orders.record_duplicate(order_id, source.get("key") or "", execution_arn, now)
        result = {
            "duplicate": True,
            "orderId": order_id,
            "existingStatus": existing["status"],
            "samePayload": existing.get("payloadHash") == payload_hash,
            "originalExecutionArn": existing["executionArn"],
        }
        log("duplicate_order_ignored", **result)
        return result
