"""Stock movements: every method is ONE transaction over the order header and its products.

availableQuantity --reserve--> reservedQuantity --commit--> soldQuantity
availableQuantity <--close---- reservedQuantity
"""

from orderlib import aws
from orderlib.errors import OrderConditionFailed, StockConditionFailed
from orderlib.money import money, to_decimal
from orderlib.repositories._dynamo import TransactionCancelled, header_key, transact
from orderlib.util import CONFIRMED, ITEM_SK_PREFIX, PENDING_PAYMENT, RECEIVED


class DynamoInventoryRepository:
    def reserve(self, order_id, execution_arn, pricing, now):
        lines = pricing["lines"]
        header = self._header_update(
            order_id,
            "SET #status = :pending, inventoryStatus = :reserved, subtotal = :subtotal, discountRate = :rate, "
            "discountAmount = :discount, deliveryCharge = :delivery, totalAmount = :total, totalQuantity = :qty, "
            "currency = :currency, reservedAt = :now, updatedAt = :now",
            "#status = :received AND inventoryStatus = :none AND executionArn = :arn",
            {
                ":pending": PENDING_PAYMENT,
                ":received": RECEIVED,
                ":reserved": "RESERVED",
                ":none": "NONE",
                ":arn": execution_arn,
                ":subtotal": money(pricing["subtotal"]),
                ":rate": to_decimal(pricing["discountRate"]),
                ":discount": money(pricing["discountAmount"]),
                ":delivery": money(pricing["deliveryCharge"]),
                ":total": money(pricing["totalAmount"]),
                ":qty": int(pricing["totalQuantity"]),
                ":currency": pricing["currency"],
                ":now": now,
            },
        )
        # The condition also fails when the product does not exist, so the update can never
        # create a phantom product.
        stock = [
            self._product_update(
                line["productId"],
                "SET availableQuantity = availableQuantity - :q, "
                "reservedQuantity = if_not_exists(reservedQuantity, :zero) + :q, updatedAt = :now",
                "availableQuantity >= :q",
                {":q": int(line["quantity"]), ":zero": 0, ":now": now},
            )
            for line in lines
        ]
        items = [
            {
                "Put": {
                    "TableName": aws.env("ORDERS_TABLE"),
                    "Item": {
                        "orderId": order_id,
                        "sk": f"{ITEM_SK_PREFIX}{line['productId']}",
                        "productId": line["productId"],
                        "productName": line.get("productName"),
                        "quantity": int(line["quantity"]),
                        "unitPrice": money(line["unitPrice"]),
                        "lineTotal": money(line["lineTotal"]),
                        "createdAt": now,
                    },
                }
            }
            for line in lines
        ]
        # No ClientRequestToken on purpose: a retry carries a new timestamp, which DynamoDB
        # would reject as a parameter mismatch. The header condition makes retries safe.
        self._run([header, *stock, *items], [line["productId"] for line in lines])

    def commit(self, order_id, items, now):
        header = self._header_update(
            order_id,
            "SET #status = :confirmed, inventoryStatus = :committed, processedAt = :now, processedDate = :date, "
            "confirmedAt = :now, updatedAt = :now",
            "#status = :pending AND inventoryStatus = :reserved AND paymentStatus = :captured",
            {
                ":confirmed": CONFIRMED,
                ":committed": "COMMITTED",
                ":pending": PENDING_PAYMENT,
                ":reserved": "RESERVED",
                ":captured": "CAPTURED",
                ":now": now,
                ":date": now[:10],
            },
        )
        stock = [
            self._product_update(
                item["productId"],
                "SET reservedQuantity = reservedQuantity - :q, soldQuantity = if_not_exists(soldQuantity, :zero) + :q, updatedAt = :now",
                "reservedQuantity >= :q",
                {":q": int(item["quantity"]), ":zero": 0, ":now": now},
            )
            for item in items
        ]
        self._run([header, *stock], [item["productId"] for item in items])

    def close(self, header, items, status, details, now):
        release = header["inventoryStatus"] == "RESERVED"
        sets = ["#status = :final", "processedAt = :now", "processedDate = :date", "updatedAt = :now"]
        values = {
            ":final": status,
            ":now": now,
            ":date": now[:10],
            ":received": RECEIVED,
            ":pending": PENDING_PAYMENT,
            ":inventory": header["inventoryStatus"],
        }
        for name, value in details.items():
            sets.append(f"{name} = :{name}")
            values[f":{name}"] = value
        if release:
            sets += ["inventoryStatus = :released", "releasedAt = :now"]
            values[":released"] = "RELEASED"
        actions = [
            self._header_update(
                header["orderId"],
                "SET " + ", ".join(sets),
                "#status IN (:received, :pending) AND inventoryStatus = :inventory",
                values,
            )
        ]
        released = items if release else []
        actions += [
            self._product_update(
                item["productId"],
                "SET availableQuantity = availableQuantity + :q, reservedQuantity = reservedQuantity - :q, updatedAt = :now",
                "reservedQuantity >= :q",
                {":q": int(item["quantity"]), ":now": now},
            )
            for item in released
        ]
        self._run(actions, [item["productId"] for item in released])

    @staticmethod
    def _run(actions, product_ids):
        """actions[0] is the order header, actions[1..n] are the products, in this order."""
        try:
            transact(actions)
        except TransactionCancelled as exc:
            if exc.failed(0):
                raise OrderConditionFailed(str(exc)) from exc
            failed = [pid for index, pid in enumerate(product_ids, start=1) if exc.failed(index)]
            if failed:
                raise StockConditionFailed(failed) from exc
            raise

    @staticmethod
    def _header_update(order_id, update, condition, values):
        return {
            "Update": {
                "TableName": aws.env("ORDERS_TABLE"),
                "Key": header_key(order_id),
                "UpdateExpression": update,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": values,
            }
        }

    @staticmethod
    def _product_update(product_id, update, condition, values):
        return {
            "Update": {
                "TableName": aws.env("PRODUCTS_TABLE"),
                "Key": {"productId": product_id},
                "UpdateExpression": update,
                "ConditionExpression": condition,
                "ExpressionAttributeValues": values,
            }
        }
