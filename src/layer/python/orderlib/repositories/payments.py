"""Payment records (sk = PAYMENT): the persistent idempotency record of each charge.

Payment state is never kept in Lambda memory. Status, amount and the attempt counter are
in DynamoDB, so any execution environment can continue where another one stopped.
"""

from orderlib import aws
from orderlib.errors import OrderConditionFailed
from orderlib.repositories._dynamo import TransactionCancelled, header_key, payment_key, transact, translate_errors
from orderlib.util import CONFIRMED, PENDING_PAYMENT


class DynamoPaymentRepository:
    def get(self, order_id):
        with translate_errors():
            return aws.orders_table().get_item(Key=payment_key(order_id), ConsistentRead=True).get("Item")

    def start_attempt(self, order_id, amount, currency, method, now):
        with translate_errors():
            return aws.orders_table().update_item(
                Key=payment_key(order_id),
                UpdateExpression=(
                    "ADD attempts :one SET amount = if_not_exists(amount, :amount), currency = :currency, "
                    "paymentMethod = :method, provider = :provider, createdAt = if_not_exists(createdAt, :now), "
                    "updatedAt = :now, #status = if_not_exists(#status, :pending)"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":one": 1,
                    ":amount": amount,
                    ":currency": currency,
                    ":method": method,
                    ":provider": "SIMULATED",
                    ":now": now,
                    ":pending": "PENDING",
                },
                ReturnValues="ALL_NEW",
            )["Attributes"]

    def record_temporary_error(self, order_id, message, now):
        with translate_errors():
            aws.orders_table().update_item(
                Key=payment_key(order_id),
                UpdateExpression="SET lastError = :error, lastErrorAt = :now",
                ExpressionAttributeValues={":error": message, ":now": now},
            )

    def capture(self, order_id, payment_id, now):
        self._change_status(
            order_id,
            expected="PENDING",
            status="CAPTURED",
            now=now,
            payment_fields={"paymentId": payment_id, "capturedAt": now},
            header_fields={"paymentId": payment_id},
            # never take money for an order that was closed in the meantime
            header_condition="#status = :orderStatus",
            order_status=PENDING_PAYMENT,
        )

    def decline(self, order_id, reason, now):
        self._change_status(
            order_id,
            expected="PENDING",
            status="DECLINED",
            now=now,
            payment_fields={"declineReason": reason},
            header_fields={},
            header_condition="#status = :orderStatus",
            order_status=PENDING_PAYMENT,
        )

    def refund(self, order_id, reason, now):
        self._change_status(
            order_id,
            expected="CAPTURED",
            status="REFUNDED",
            now=now,
            payment_fields={"refundReason": reason, "refundedAt": now},
            header_fields={},
            # never refund an order that was confirmed in the meantime
            header_condition="#status <> :orderStatus",
            order_status=CONFIRMED,
        )

    @staticmethod
    def _change_status(order_id, *, expected, status, now, payment_fields, header_fields, header_condition, order_status):
        """Payment record and order header change together or not at all."""

        def update(key, target, fields, condition, extra):
            sets = [f"{target} = :new", "updatedAt = :now", *(f"{name} = :{name}" for name in fields)]
            return {
                "Update": {
                    "TableName": aws.env("ORDERS_TABLE"),
                    "Key": key,
                    "UpdateExpression": "SET " + ", ".join(sets),
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {":new": status, ":now": now, **extra, **{f":{k}": v for k, v in fields.items()}},
                }
            }

        payment = update(payment_key(order_id), "#status", payment_fields, "#status = :expected", {":expected": expected})
        header = update(header_key(order_id), "paymentStatus", header_fields, header_condition, {":orderStatus": order_status})
        try:
            transact([payment, header])
        except TransactionCancelled as exc:
            raise OrderConditionFailed(f"payment is not {expected} or the order was closed") from exc
